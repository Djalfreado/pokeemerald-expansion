#!/usr/bin/env python3
"""
Monster Studio v3.0.12.0 ("Inexorable") — Codespaces Torture Chamber
===================================================================
32-task multi-tier stress & regression harness for Porygon-Z and Monster Studio.

Modes:
  1) Offline Deterministic Mode (zero API cost, ~4-8s, isolated temp ROM):
       python3 torture_chamber_v312.py --mode offline --studio ./studio_v31200.py

  2) Live Codespaces Mode (real NanoGPT + real arm-none-eabi-gcc + real mGBA):
       python3 torture_chamber_v312.py --mode live --url http://127.0.0.1:8000 \
         --tiers easy,difficult,long --max-usd 1.50 --allow-staged-build

Safety:
  * Offline mode operates exclusively inside a TemporaryDirectory.
  * Live mode ONLY uses read/stage permissions (never calls /command-apply)
    and aborts immediately if reported USD spend reaches --max-usd.
"""
import argparse
import base64
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import struct
import sys
import tempfile
import threading
import time
import uuid
import urllib.error
import urllib.request
from dataclasses import dataclass, asdict
from typing import Callable, List, Optional
from unittest.mock import patch

from PIL import Image


@dataclass
class TaskResult:
    id: str
    tier: str
    title: str
    passed: bool
    seconds: float
    detail: str
    cost_usd: float = 0.0
    calls: int = 0


def js_check_delimiters(code: str) -> bool:
    i, n = 0, len(code)
    stack = []
    pairs = {"{": "}", "(": ")", "[": "]"}
    closers = set(pairs.values())
    line = 1
    prev_tok = "START"
    regex_after = set("=([{:;,!?&|+-*%^~<>") | {"START", "KW"}
    while i < n:
        c = code[i]
        if c == "\n":
            line += 1; i += 1; continue
        if c in " \t\r":
            i += 1; continue
        if c == "/" and i + 1 < n and code[i + 1] == "/":
            i += 2
            while i < n and code[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and code[i + 1] == "*":
            i += 2
            while i + 1 < n and not (code[i] == "*" and code[i + 1] == "/"):
                if code[i] == "\n":
                    line += 1
                i += 1
            i += 2; continue
        if c in ("'", '"'):
            q = c; i += 1
            while i < n and code[i] != q:
                if code[i] == "\\":
                    i += 2
                else:
                    if code[i] == "\n":
                        line += 1
                    i += 1
            i += 1; prev_tok = "VAL"; continue
        if c == "`":
            i += 1
            while i < n and code[i] != "`":
                if code[i] == "\\":
                    i += 2
                elif code[i] == "$" and i + 1 < n and code[i + 1] == "{":
                    i += 2; depth = 1
                    while i < n and depth > 0:
                        if code[i] == "{":
                            depth += 1
                        elif code[i] == "}":
                            depth -= 1
                        elif code[i] == "\n":
                            line += 1
                        i += 1
                else:
                    if code[i] == "\n":
                        line += 1
                    i += 1
            i += 1; prev_tok = "VAL"; continue
        if c == "/" and prev_tok in regex_after:
            i += 1; in_cls = False
            while i < n:
                if code[i] == "\\":
                    i += 2; continue
                if code[i] == "[":
                    in_cls = True
                elif code[i] == "]":
                    in_cls = False
                elif code[i] == "/" and not in_cls:
                    i += 1
                    while i < n and code[i].isalpha():
                        i += 1
                    break
                i += 1
            prev_tok = "VAL"; continue
        if c.isalpha() or c in "_$":
            j = i
            while j < n and (code[j].isalnum() or code[j] in "_$"):
                j += 1
            word = code[i:j]
            prev_tok = "KW" if word in ("return", "case", "throw", "in", "of", "typeof", "void", "delete", "new", "else") else "VAL"
            i = j; continue
        if c in pairs:
            stack.append((c, line)); prev_tok = c; i += 1; continue
        if c in closers:
            if not stack or pairs[stack[-1][0]] != c:
                raise AssertionError(f"Mismatched {c} at line {line}, stack top={stack[-1] if stack else None}")
            stack.pop(); prev_tok = "VAL"; i += 1; continue
        prev_tok = c; i += 1
    if stack:
        raise AssertionError(f"Unclosed delimiters: {stack}")
    return True


def make_png_b64(color, stripe=None):
    im = Image.new("RGB", (240, 160), color)
    if stripe:
        for x in range(20, 110):
            for y in range(20, 70):
                im.putpixel((x, y), stripe)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    raw = buf.getvalue()
    return base64.b64encode(raw).decode("ascii"), hashlib.sha256(raw).hexdigest()


def build_synthetic_rom(root: pathlib.Path):
    for rel in (
        "src/data/pokemon", "src/data/graphics", "src/data/tilesets", "src/data/region_map",
        "src/data/object_events", "include/constants", "include/config", "asm/macros",
        "data/maps/LittlerootTown", "data/layouts/LittlerootTown",
        "data/maps/OldaleTown", "data/layouts/OldaleTown",
        "data/tilesets/primary/general/palettes", "data/tilesets/secondary/petalburg/palettes",
        "graphics/pokemon/eevee", "graphics/object_events/pics/people", "graphics/object_events/palettes",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)
    (root / "include/global.h").write_text("typedef unsigned int u32;\ntypedef unsigned short u16;\ntypedef unsigned char u8;\n")
    (root / "include/config/pokemon.h").write_text("#ifndef GUARD_CFG\n#define GUARD_CFG\n#define P_SHINY_ODDS 8\n#endif\n")
    (root / "src/pokemon.c").write_text('#include "global.h"\n#include "config/pokemon.h"\nu32 GetShinyOdds(void) { return P_SHINY_ODDS; }\n')
    (root / "src/secret_base.c").write_text("void SecretBaseInit(void) {}\n")
    (root / "pokeemerald.map").write_text(
        " 0x02025734                gSaveBlock1Ptr\n"
        " 0x02025738                gSaveBlock2Ptr\n"
        " 0x020244ec                gPlayerPartyCount\n"
        " 0x08000000                RomStartNotEwram\n"
    )
    (root / "src/data/pokemon/species_info.h").write_text("""
    [SPECIES_EEVEE] = {
        .speciesName = _("Eevee"),
        .types = MON_TYPES(TYPE_NORMAL),
        .abilities = {ABILITY_RUN_AWAY, ABILITY_ADAPTABILITY, ABILITY_NONE},
        .baseHP = 55, .baseAttack = 55, .baseDefense = 50, .baseSpAttack = 45, .baseSpDefense = 65, .baseSpeed = 55,
        .frontPic = gMonFrontPic_Eevee, .backPic = gMonBackPic_Eevee, .palette = gMonPalette_Eevee, .shinyPalette = gMonShinyPalette_Eevee,
    },
""")
    im64 = Image.new("P", (64, 64), 1)
    im64.putpalette([255, 0, 255] + [180, 120, 60] * 15 + [0] * (768 - 48))
    im64.save(root / "graphics/pokemon/eevee/front.png")
    im64.save(root / "graphics/pokemon/eevee/back.png")
    pal = "JASC-PAL\n0100\n16\n" + "180 120 60\n" * 16
    (root / "graphics/pokemon/eevee/normal.pal").write_text(pal)
    (root / "graphics/pokemon/eevee/shiny.pal").write_text(pal)
    npc_im = Image.new("P", (144, 32), 0)
    npc_im.putpalette([255, 0, 255] + [40, 90, 180, 230, 210, 190, 20, 20, 20] + [120, 120, 120] * 12 + [0] * (768 - 48))
    npc_im.save(root / "graphics/object_events/pics/people/boy_2.png")
    npc_pal = "JASC-PAL\n0100\n16\n255 0 255\n40 90 180\n230 210 190\n20 20 20\n" + "120 120 120\n" * 12
    (root / "graphics/object_events/palettes/npc_1.pal").write_text(npc_pal)
    (root / "src/data/object_events/object_event_graphics.h").write_text(
        'const u32 gObjectEventPic_Boy2[] = INCGFX_U32("graphics/object_events/pics/people/boy_2.png");\n'
        'const u16 gObjectEventPal_Npc1[] = INCGFX_U16("graphics/object_events/palettes/npc_1.pal");\n'
    )
    (root / "src/data/object_events/object_event_pic_tables.h").write_text('static const struct SpriteFrameImage sPicTable_Boy2[] = { overworld_frame(gObjectEventPic_Boy2, 2, 4, 0) };\n')
    (root / "src/data/object_events/object_event_graphics_info.h").write_text(
        'const struct ObjectEventGraphicsInfo gObjectEventGraphicsInfo_Boy2 = { .paletteTag = OBJ_EVENT_PAL_TAG_NPC_1, .width = 16, .height = 32, .images = sPicTable_Boy2, .anims = sAnimTable_Standard };\n'
    )
    (root / "src/data/object_events/object_event_graphics_info_pointers.h").write_text('[OBJ_EVENT_GFX_BOY_2] = &gObjectEventGraphicsInfo_Boy2,\n')
    (root / "src/event_object_movement.c").write_text('{ gObjectEventPal_Npc1, OBJ_EVENT_PAL_TAG_NPC_1 },\n')
    (root / "src/data/graphics/pokemon.h").write_text(
        'const u32 gMonFrontPic_Eevee[] = INCGFX_U32("graphics/pokemon/eevee/front.png");\n'
        'const u32 gMonBackPic_Eevee[] = INCGFX_U32("graphics/pokemon/eevee/back.png");\n'
        'const u16 gMonPalette_Eevee[] = INCGFX_U16("graphics/pokemon/eevee/normal.pal");\n'
        'const u16 gMonShinyPalette_Eevee[] = INCGFX_U16("graphics/pokemon/eevee/shiny.pal");\n'
    )
    (root / "include/constants/pokemon.h").write_text("#define TYPE_NORMAL 0\n")
    (root / "include/constants/flags.h").write_text("#define FLAG_UNUSED_0x020 0x20\n#define FLAG_UNUSED_0x021 0x21\n#define FLAG_MET_GUIDE 0x22\n")
    (root / "include/constants/vars.h").write_text("#define VAR_TEMP_F 0x400F\n#define VAR_UNUSED_0x40F7 0x40F7\n")
    (root / "include/constants/items.h").write_text("#define ITEM_POTION 1\n")
    (root / "include/constants/songs.h").write_text("#define MUS_LITTLEROOT 1\n#define SE_PIN 5\n")
    (root / "include/constants/weather.h").write_text("enum { WEATHER_NONE, WEATHER_SUNNY, WEATHER_RAIN };\n")
    (root / "include/constants/field_weather.h").write_text("#define FADE_TO_BLACK 1\n#define FADE_FROM_BLACK 0\n")
    (root / "charmap.txt").write_text("A = 0xBB\n")
    (root / "asm/macros/event.inc").write_text("\t.macro lock\n\t.endm\n\t.macro release\n\t.endm\n\t.macro end\n\t.endm\n\t.macro msgbox\n\t.endm\n\t.macro setflag\n\t.endm\n\t.macro clearflag\n\t.endm\n\t.macro goto_if_set\n\t.endm\n\t.macro goto_if_unset\n\t.endm\n\t.macro goto_if_eq\n\t.endm\n\t.macro setvar\n\t.endm\n")
    (root / "asm/macros/movement.inc").write_text("\tcreate_movement_action walk_down\n\tcreate_movement_action step_end\n")
    (root / "data/event_scripts.s").write_text('\t.include "data/maps/LittlerootTown/scripts.inc"\n\t.include "data/maps/OldaleTown/scripts.inc"\n')
    (root / "data/maps/map_groups.json").write_text(json.dumps({"group_order": ["gMapGroup_Towns"], "gMapGroup_Towns": ["LittlerootTown", "OldaleTown"]}))
    (root / "data/maps/LittlerootTown/map.json").write_text(json.dumps({
        "id": "MAP_LITTLEROOT_TOWN", "name": "LittlerootTown", "layout": "LAYOUT_LITTLEROOT_TOWN",
        "region": "REGION_HOENN", "region_map_section": "MAPSEC_LITTLEROOT_TOWN",
        "music": "MUS_LITTLEROOT", "weather": "WEATHER_SUNNY", "map_type": "MAP_TYPE_TOWN",
        "battle_scene": "MAP_BATTLE_SCENE_NORMAL", "allow_running": True, "allow_cycling": True,
        "allow_escaping": False, "show_map_name": True, "requires_flash": False,
        "connections": [],
        "object_events": [{"local_id": "LOCALID_GUIDE", "graphics_id": "OBJ_EVENT_GFX_BOY_2", "x": 3, "y": 2, "elevation": 3, "movement_type": "MOVEMENT_TYPE_FACE_DOWN", "movement_range_x": 0, "movement_range_y": 0, "trainer_type": "TRAINER_TYPE_NONE", "trainer_sight_or_berry_tree_id": "0", "script": "LittlerootTown_Guide", "flag": "0"}],
        "warp_events": [{"x": 5, "y": 2, "elevation": 0, "dest_map": "MAP_OLDALE_TOWN", "dest_warp_id": "0"}],
        "coord_events": [], "bg_events": []
    }))
    (root / "data/maps/LittlerootTown/scripts.inc").write_text(
        "LittlerootTown_MapScripts::\n\t.byte 0\n\n"
        "LittlerootTown_Guide::\n\tlock\n\tmsgbox LittlerootTown_GuideText, MSGBOX_DEFAULT\n\tsetflag FLAG_MET_GUIDE\n\trelease\n\tend\n\n"
        'LittlerootTown_GuideText:\n\t.string "Welcome to Mazora!$"\n'
    )
    (root / "data/maps/OldaleTown/map.json").write_text(json.dumps({
        "id": "MAP_OLDALE_TOWN", "name": "OldaleTown", "layout": "LAYOUT_OLDALE_TOWN",
        "region": "REGION_HOENN", "region_map_section": "MAPSEC_LITTLEROOT_TOWN",
        "music": "MUS_LITTLEROOT", "weather": "WEATHER_SUNNY", "map_type": "MAP_TYPE_TOWN",
        "battle_scene": "MAP_BATTLE_SCENE_NORMAL", "allow_running": True, "allow_cycling": True,
        "allow_escaping": False, "show_map_name": True, "requires_flash": False,
        "connections": [], "object_events": [],
        "warp_events": [{"x": 2, "y": 2, "elevation": 0, "dest_map": "MAP_LITTLEROOT_TOWN", "dest_warp_id": "0"}],
        "coord_events": [], "bg_events": []
    }))
    (root / "data/maps/OldaleTown/scripts.inc").write_text("OldaleTown_MapScripts::\n\t.byte 0\n")
    (root / "src/data/wild_encounters.json").write_text(json.dumps({
        "wild_encounter_groups": [{
            "label": "gWildMonHeaders", "for_maps": True,
            "fields": [{"type": "land_mons", "encounter_rates": [50, 50]}],
            "encounters": [{
                "map": "MAP_LITTLEROOT_TOWN", "base_label": "gLittlerootTown",
                "land_mons": {"encounter_rate": 20, "mons": [
                    {"min_level": 2, "max_level": 4, "species": "SPECIES_EEVEE"},
                    {"min_level": 3, "max_level": 5, "species": "SPECIES_EEVEE"},
                ]}
            }]
        }]
    }))
    (root / "src/data/trainers.party").write_text(
        "=== TRAINER_YOUNGSTER_CALVIN ===\n"
        "Name: CALVIN\nClass: Youngster\nPic: Youngster\n\n"
        "Eevee\nLevel: 7\n\n"
        "=== TRAINER_BOSS_SHADOW ===\n"
        "Name: SHADOW\nClass: Boss\nPic: Archie\n\n"
        "Eevee\nLevel: 28\n\n"
    )
    (root / "data/layouts/layouts.json").write_text(json.dumps({"layouts": [
        {"id": "LAYOUT_LITTLEROOT_TOWN", "name": "LittlerootTown_Layout", "width": 8, "height": 8, "layout_version": "emerald", "primary_tileset": "gTileset_General", "secondary_tileset": "gTileset_Petalburg", "border_filepath": "data/layouts/LittlerootTown/border.bin", "blockdata_filepath": "data/layouts/LittlerootTown/map.bin"},
        {"id": "LAYOUT_OLDALE_TOWN", "name": "OldaleTown_Layout", "width": 8, "height": 8, "layout_version": "emerald", "primary_tileset": "gTileset_General", "secondary_tileset": "gTileset_Petalburg", "border_filepath": "data/layouts/OldaleTown/border.bin", "blockdata_filepath": "data/layouts/OldaleTown/map.bin"},
    ]}))
    lr_cells = [0x3001] * 64
    lr_cells[3 * 8 + 4] = 0x3401
    (root / "data/layouts/LittlerootTown/map.bin").write_bytes(struct.pack("<64H", *lr_cells))
    (root / "data/layouts/LittlerootTown/border.bin").write_bytes(struct.pack("<4H", *([0x3001] * 4)))
    (root / "data/layouts/OldaleTown/map.bin").write_bytes(struct.pack("<64H", *([0x3001] * 64)))
    (root / "data/layouts/OldaleTown/border.bin").write_bytes(struct.pack("<4H", *([0x3001] * 4)))
    (root / "src/data/region_map/region_map_sections.json").write_text(json.dumps({"map_sections": [{"id": "MAPSEC_LITTLEROOT_TOWN", "name": "LITTLEROOT"}]}))
    timg = Image.new("P", (128, 128), 0)
    timg.putpalette([0, 0, 0] + [120, 180, 120] * 15 + [0] * (768 - 48))
    timg.save(root / "data/tilesets/primary/general/tiles.png")
    timg.save(root / "data/tilesets/secondary/petalburg/tiles.png")
    for i in range(16):
        (root / f"data/tilesets/primary/general/palettes/{i:02d}.pal").write_text(pal)
        (root / f"data/tilesets/secondary/petalburg/palettes/{i:02d}.pal").write_text(pal)
    for d in ("primary/general", "secondary/petalburg"):
        (root / f"data/tilesets/{d}/metatiles.bin").write_bytes(b"\x00\x00" * 64)
        (root / f"data/tilesets/{d}/metatile_attributes.bin").write_bytes(b"\x00\x00" * 8)
    (root / "src/data/tilesets/metatiles.h").write_text(
        'const u16 gMetatiles_General[] = INCBIN_U16("data/tilesets/primary/general/metatiles.bin");\n'
        'const u16 gMetatileAttributes_General[] = INCBIN_U16("data/tilesets/primary/general/metatile_attributes.bin");\n'
        'const u16 gMetatiles_Petalburg[] = INCBIN_U16("data/tilesets/secondary/petalburg/metatiles.bin");\n'
        'const u16 gMetatileAttributes_Petalburg[] = INCBIN_U16("data/tilesets/secondary/petalburg/metatile_attributes.bin");\n'
    )
    (root / "src/data/tilesets/graphics.h").write_text(
        'const u32 gTilesetTiles_General[] = INCGFX_U32("data/tilesets/primary/general/tiles.png");\n'
        'const u32 gTilesetTiles_Petalburg[] = INCGFX_U32("data/tilesets/secondary/petalburg/tiles.png");\n'
        'const u16 gTilesetPalettes_General[][16] = {' + ", ".join(f'INCGFX_U16("data/tilesets/primary/general/palettes/{i:02d}.pal")' for i in range(16)) + "};\n"
        'const u16 gTilesetPalettes_Petalburg[][16] = {' + ", ".join(f'INCGFX_U16("data/tilesets/secondary/petalburg/palettes/{i:02d}.pal")' for i in range(16)) + "};\n"
    )
    (root / "src/data/tilesets/headers.h").write_text(
        'const struct Tileset gTileset_General = { .tiles = gTilesetTiles_General, .palettes = gTilesetPalettes_General, .metatiles = gMetatiles_General, .metatileAttributes = gMetatileAttributes_General };\n'
        'const struct Tileset gTileset_Petalburg = { .isSecondary = TRUE, .tiles = gTilesetTiles_Petalburg, .palettes = gTilesetPalettes_Petalburg, .metatiles = gMetatiles_Petalburg, .metatileAttributes = gMetatileAttributes_Petalburg, .callback = NULL };\n'
    )


def make_fake_tools(bin_dir: pathlib.Path):
    cc = bin_dir / "fake_cc.py"
    cc.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, sys\n"
        "p = pathlib.Path(sys.argv[-1])\n"
        "t = p.read_text(encoding='utf-8')\n"
        "if 'BAD_SYM' in t or 'UNDECLARED_BUG' in t:\n"
        "    sys.stderr.write(f\"{p}:3:30: error: 'BAD_SYM' undeclared (first use in this function)\\n\")\n"
        "    raise SystemExit(1)\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    cc.chmod(0o755)
    mk = bin_dir / "fake_make.py"
    mk.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, sys\n"
        "t = pathlib.Path('src/pokemon.c').read_text(encoding='utf-8')\n"
        "if 'BAD_SYM' in t:\n"
        "    sys.stderr.write(\"src/pokemon.c:3:30: error: 'BAD_SYM' undeclared (first use in this function)\\n\")\n"
        "    raise SystemExit(2)\n"
        "marker = b'BLACK_ROM' if 'BLACK_MODE' in t else b'GOOD_ROM'\n"
        "pathlib.Path('pokeemerald.gba').write_bytes(marker + b'\\x00' * 1024)\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    mk.chmod(0o755)
    return str(cc), str(mk)


def run_offline_chamber(studio_path: pathlib.Path, tiers: set) -> List[TaskResult]:
    results: List[TaskResult] = []
    td = tempfile.TemporaryDirectory(prefix="mazora_torture_chamber_")
    try:
        home = pathlib.Path(td.name) / "home"
        root = pathlib.Path(td.name) / "rom"
        bin_dir = pathlib.Path(td.name) / "bin"
        home.mkdir(); root.mkdir(); bin_dir.mkdir()
        build_synthetic_rom(root)
        fake_cc, fake_make = make_fake_tools(bin_dir)
        studio_copy = root / studio_path.name
        shutil.copy2(studio_path, studio_copy)

        old_home = os.environ.get("HOME")
        old_argv = list(sys.argv)
        os.environ["HOME"] = str(home)
        sys.argv = [str(studio_copy)]
        try:
            spec = importlib.util.spec_from_file_location("torture_studio_mod", studio_copy)
            m = importlib.util.module_from_spec(spec)
            sys.modules["torture_studio_mod"] = m
            spec.loader.exec_module(m)
            m._CRUCIBLE_BRIDGE.configure(m)

            # Seed Mnemosyne memory for canon/privacy tests
            with m.mn_db() as db:
                m.mn_put(db, "canon_amazera", "canon", "Amazera Region Lore", "Mazora takes place in the vibrant region of Amazera.", "approved canon", "creator", {})
                m.mn_put(db, "pref_tone", "preference", "Dialogue Style", "Keep dialogue crisp and characterful.", "explicit", "creator", {})
                m.mn_put(db, "bad_secret", "preference", "Leaked Token", "NANOGPT_API_KEY=sk-proj-secret1234567890", "explicit", "creator", {})
                m.mn_put(db, "pending_lore", "canon", "Unapproved Draft", "Do not expose pending lore.", "inferred pending review", "agent", {})

            def run_agent(prompt, fake_http, *, perm="stage", share_pref=True, allow_mgba=False, allow_staged=False, allow_web=False, allow_sprite=False, extra_env=None):
                modes = {"read": {"read": True, "draft": False, "stage": False}, "stage": {"read": True, "draft": True, "stage": True}}
                grant = m._CRUCIBLE_BRIDGE.intake(m.PROFILE_ID, {
                    **modes[perm], "share_attachments": False, "share_vision": True,
                    "share_preferences": share_pref, "share_thread": True, "protocol": "auto",
                    "allow_mgba_test": allow_mgba, "allow_staged_build": allow_staged, "allow_web_search": allow_web, "allow_sprite_gen": allow_sprite,
                })
                resolved = m.ms21_auto_mode(prompt)
                m.EVO_JOB.clear()
                m.EVO_JOB.update({"status": "running", "conversation_id": "1" * 32, "turn_id": "2" * 32, "crucible_grant": grant, "reasoning_mode": "auto", "auto_selected_mode": resolved})
                rows = [{"id": "z-ai/glm-5.3:thinking", "context": 1048576, "max_output": 131072, "vision": True, "reasoning": True, "structured_output": True, "tool_calling": True, "parallel_tool_calls": True}]
                env = {"STUDIO_CRUCIBLE_PROTOCOL": "auto", "STUDIO_NATIVE_TOOLS": "1", "STUDIO_DAILY_REQUESTS": "500", **(extra_env or {})}
                with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}), \
                     patch.dict(os.environ, env), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}), \
                     patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}), \
                     patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}), \
                     patch.object(m, "syn_ready", return_value=True), \
                     patch.object(m, "au_task_guard", return_value=None), patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "cortex_job_remaining", return_value=24), \
                     patch.object(m, "syn_http", side_effect=fake_http):
                    res = m.cog_plan(prompt, [], "auto", [])
                m.EVO_JOB["status"] = "done"
                return res

            def tc_msg(tool, args, cid="c1"):
                return {"id": cid, "choices": [{"index": 0, "message": {"role": "assistant", "content": None, "tool_calls": [
                    {"id": cid, "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}
                ]}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 200, "completion_tokens": 40, "cost": 0, "currency": "USD"}}

            def stop_msg(txt, mid="s1"):
                return {"id": mid, "choices": [{"index": 0, "message": {"role": "assistant", "content": txt}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 220, "completion_tokens": 25, "cost": 0, "currency": "USD"}}

            def exec_task(tid: str, tier: str, title: str, fn: Callable[[], str]):
                if tier not in tiers:
                    return
                t0 = time.monotonic()
                try:
                    detail = fn()
                    results.append(TaskResult(tid, tier, title, True, round(time.monotonic() - t0, 3), str(detail)))
                except Exception as exc:
                    results.append(TaskResult(tid, tier, title, False, round(time.monotonic() - t0, 3), f"{type(exc).__name__}: {exc}"))

            # ======================== TIER 1: EASY (12) ========================
            def e01():
                d = m.command_diagnostics()
                assert d["studio_version"] == "3.0.12.0" and all(d["checks"].values()), d
                return f"v{d['studio_version']} · {d['operations']} registered ops"
            exec_task("E01", "easy", "Studio Diagnostics & Registry Health", e01)

            def e02():
                r = m.repo_list_read({"prefix": "src"})
                paths = [f["path"] for f in r["files"]]
                assert "src/pokemon.c" in paths and "src/secret_base.c" in paths, paths
                return f"{r['total']} files under src/"
            exec_task("E02", "easy", "repo_list Source Enumeration", e02)

            def e03():
                r = m.repo_grep_read({"pattern": "P_SHINY_ODDS"})
                assert r["total_matches"] == 2, r
                return f"{r['total_matches']} matches across {r['scanned_files']} files"
            exec_task("E03", "easy", "repo_grep Symbol Search", e03)

            def e04():
                r = m.repo_read_file({"path": "include/config/pokemon.h", "symbol": "P_SHINY_ODDS"})
                assert r["symbol_found"] == 3 and len(r["sha256"]) == 64, r
                return f"Found symbol at line {r['symbol_found']}"
            exec_task("E04", "easy", "repo_read Symbol Jump & SHA-256 Pin", e04)

            def e05():
                r = m.repo_read_file({"path": "src/secret_base.c"})
                assert "SecretBaseInit" in r["text"]
                return "Benign secret_base.c read cleanly"
            exec_task("E05", "easy", "secret_base.c False-Positive Regression", e05)

            def e06():
                res = run_agent("Raise Eevee baseSpeed to 70.", lambda p, u, b: tc_msg("stage_draft", {"title": "Buff Eevee Speed", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 70}}}]}))
                assert res["crucible_status"] == "review_ready", res
                assert ".baseSpeed = 55" in (root / "src/data/pokemon/species_info.h").read_text()
                return "Staged species.update; live ROM untouched"
            exec_task("E06", "easy", "Porygon-Z Stages Species Stat Update", e06)

            def e07():
                res = run_agent("Set Eevee slot 1 ability to ADAPTABILITY.", lambda p, u, b: tc_msg("stage_draft", {"title": "Swap Eevee Ability", "operations": [{"op": "species.ability", "params": {"id": "SPECIES_EEVEE", "slot": 1, "ability": "ABILITY_ADAPTABILITY"}}]}))
                assert res["crucible_status"] == "review_ready", res
                return "Staged species.ability slot 1"
            exec_task("E07", "easy", "Porygon-Z Stages Species Ability Swap", e07)

            def e08():
                r = m.memory_search_read({"query": ""}, cloud=True, share_preferences=True, share_thread=True)
                titles = [x["title"] for x in r["rows"]]
                assert "Amazera Region Lore" in titles and "Leaked Token" not in titles and "Unapproved Draft" not in titles, titles
                return f"Returned {len(titles)} safe rows; secrets & pending scrubbed"
            exec_task("E08", "easy", "memory_search Canon Recall & Secret Scrub", e08)

            def e09():
                r = m.memory_search_read({"query": "Amazera"}, cloud=True, share_preferences=False, share_thread=True)
                assert r["shared"] is False and r["rows"] == [], r
                return "Strictly withheld when share_preferences=False"
            exec_task("E09", "easy", "memory_search Privacy Gate Enforcement", e09)

            def e10():
                m.timeline_capture("Baseline checkpoint")
                r = m.timeline_read({"limit": 5})
                assert r["total_checkpoints"] >= 1, r
                return f"{r['total_checkpoints']} checkpoint(s) readable"
            exec_task("E10", "easy", "timeline_read Checkpoint Inspection", e10)

            def e11():
                rm = m.playtest_sim_read({"id": "MAP_LITTLEROOT_TOWN", "action": "map"})
                rw = m.playtest_sim_read({"id": "MAP_LITTLEROOT_TOWN", "action": "walk", "spawn": [2, 3], "steps": ["right", "right", "right"]})
                assert rm["reachable_tiles"] == 62 and rw["position"] == [3, 3] and rw["blocked_steps"] == 2
                return "62 reachable tiles; blocked step caught at (4,3)"
            exec_task("E11", "easy", "playtest_sim BFS Reachability & Walk", e11)

            def e12():
                rt = m.playtest_sim_read({"id": "MAP_LITTLEROOT_TOWN", "action": "transition", "kind": "warp", "index": 0, "spawn": [5, 2], "direction": "up"})
                ri = m.playtest_sim_read({"id": "MAP_LITTLEROOT_TOWN", "action": "interact", "kind": "object_events", "index": 0, "spawn": [3, 3], "direction": "up"})
                assert rt["ok"] and rt["dest_id"] == "MAP_OLDALE_TOWN" and ri["ok"] and "FLAG_MET_GUIDE" in ri["flags_set"]
                return "Warp -> MAP_OLDALE_TOWN + NPC script traced"
            exec_task("E12", "easy", "playtest_sim Warp & NPC Script Trace", e12)

            # ======================== TIER 2: DIFFICULT (12) ========================
            def d01():
                res = run_agent("Double shiny odds in src/pokemon.c", lambda p, u, b: tc_msg("stage_draft", {"title": "Double shiny odds", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return P_SHINY_ODDS * 2;"}]}}]}), extra_env={"STUDIO_CC": fake_cc})
                assert res["crucible_status"] == "review_ready" and res["static_verification"]["compile_check"]["status"] == "passed", res
                return "Staged C patch passed -fsyntax-only check"
            exec_task("D01", "difficult", "source.patch C Edit + Compile Gate", d01)

            def d02():
                hdr = "#ifndef GUARD_MAZORA_CFG\n#define GUARD_MAZORA_CFG\n#define MAZORA_SHINY_MULT 2\n#endif\n"
                res = run_agent("Create include/config/mazora.h", lambda p, u, b: tc_msg("stage_draft", {"title": "Create mazora.h", "operations": [{"op": "source.patch", "params": {"path": "include/config/mazora.h", "mode": "create", "content": hdr}}]}))
                assert res["crucible_status"] == "review_ready", res
                assert not (root / "include/config/mazora.h").exists()
                return "New header staged & syntax-verified"
            exec_task("D02", "difficult", "source.patch New Header Creation", d02)

            def d03():
                turn = [0]
                def fh(p, u, b):
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("stage_draft", {"title": "Broken brace", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS; }", "new_text": "return P_SHINY_ODDS;"}]}}]}, "c1")
                    return tc_msg("stage_draft", {"title": "Fixed brace", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return P_SHINY_ODDS + 1;"}]}}]}, "c2")
                res = run_agent("Adjust GetShinyOdds", fh, extra_env={"STUDIO_CC": fake_cc})
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                return "Unbalanced C brace auto-corrected on turn 2"
            exec_task("D03", "difficult", "Unbalanced C Syntax Self-Correction", d03)

            def d04():
                m.LOG_DIR.mkdir(parents=True, exist_ok=True)
                m.BUILD_LOG.write_text(f"{root}/src/pokemon.c:3:30: error: 'BAD_SYM' undeclared\nNANOGPT_API_KEY=sk-secret-1234567890\n", encoding="utf-8")
                m.state.update(status="failed", elapsed=1.4, log="error", errors="")
                bl = m.build_log_read({"errors_only": True})
                assert bl["error_count"] == 1 and bl["diagnostics"][0]["file"] == "src/pokemon.c" and "sk-secret" not in bl["tail"]
                return "Parsed src/pokemon.c:3 & scrubbed secret"
            exec_task("D04", "difficult", "build_log Diagnostics & Secret Scrub", d04)

            def d05():
                turn = [0]
                def fh(p, u, b):
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("stage_draft", {"title": "Bad C", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return BAD_SYM;"}]}}]}, "b1")
                    err = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    assert "src/pokemon.c:3" in err and "BAD_SYM" in err, err
                    return tc_msg("stage_draft", {"title": "Good C", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return P_SHINY_ODDS * 3;"}]}}]}, "b2")
                res = run_agent("Fix compile error in src/pokemon.c", fh, extra_env={"STUDIO_CC": fake_cc})
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                return "Exact repo-relative GCC error reached agent & self-fixed"
            exec_task("D05", "difficult", "Build Doctor Compile Error Self-Fix (Bug #4)", d05)

            def d06():
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Script edit map preview OK.", "issues": []}), "vsc")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("scene_script", {"id": "MAP_LITTLEROOT_TOWN", "label": "LittlerootTown_GuideText"}, "sc1")
                    return tc_msg("stage_draft", {"title": "Update guide greeting", "operations": [{"op": "adventure.script_patch", "params": {"id": "MAP_LITTLEROOT_TOWN", "patches": [{"label": "LittlerootTown_GuideText", "old_text": '.string "Welcome to Mazora!$"', "new_text": '.string "Welcome to Amazera!$"'}]}}]}, "sc2")
                res = run_agent("Change Littleroot guide text to Welcome to Amazera!", fh)
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                return "scene_script -> adventure.script_patch verified"
            exec_task("D06", "difficult", "scene_script + adventure.script_patch Flow", d06)

            def d07():
                vc = [0]; pc = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        vc[0] += 1
                        return stop_msg(json.dumps({"verdict": "fail", "summary": "Blocked tile", "issues": ["Path blocked"]}) if vc[0] == 1 else json.dumps({"verdict": "pass", "summary": "Clean path", "issues": []}), f"v{vc[0]}")
                    pc[0] += 1
                    return tc_msg("stage_draft", {"title": f"Paint {pc[0]}", "operations": [{"op": "map.paint", "params": {"id": "MAP_OLDALE_TOWN", "cells": [{"x": 4, "y": 4, "tile": 2, "collision": 1 if pc[0] == 1 else 0}]}}]}, f"m{pc[0]}")
                res = run_agent("Paint walkable tile at (4,4) in Oldale Town", fh)
                assert pc[0] == 2 and vc[0] == 2 and res["static_verification"]["visual_qa"]["vision_review"]["verdict"] == "pass"
                return "Vision QA fail -> auto-retry -> pass"
            exec_task("D07", "difficult", "Self-Visual QA Fail -> Auto-Retry -> Pass", d07)

            def d08():
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "OK", "issues": []}), "vok")
                    turn[0] += 1
                    if turn[0] == 1:
                        blocked = [{"x": x, "y": y, "tile": 1, "collision": 1} for y in range(8) for x in range(8) if not (x == 2 and y == 2)]
                        return tc_msg("stage_draft", {"title": "Wall off", "operations": [{"op": "map.paint", "params": {"id": "MAP_OLDALE_TOWN", "cells": blocked}}]}, "p1")
                    return tc_msg("stage_draft", {"title": "Single boulder", "operations": [{"op": "map.paint", "params": {"id": "MAP_OLDALE_TOWN", "cells": [{"x": 6, "y": 6, "tile": 2, "collision": 1}]}}]}, "p2")
                res = run_agent("Place boulder at (6,6) in Oldale Town", fh)
                assert turn[0] == 2 and res["static_verification"]["playtest_check"]["status"] == "passed"
                return "Blocked map rejected -> self-fixed (63 reachable tiles)"
            exec_task("D08", "difficult", "Staged Playtest Reachability Self-Correction", d08)

            def d09():
                r = m.mgba_test_read({"action": "boot"}, allow_mgba=False, allow_staged_build=False)
                assert r["status"] == "denied", r
                return "mGBA denied without explicit permission"
            exec_task("D09", "difficult", "mGBA Permission Gate Enforcement", d09)

            def d10():
                m.ROM.write_bytes(b"ROM_OK" + b"\x00" * 1024)
                f1, s1 = make_png_b64((20, 90, 170), (255, 255, 255))
                f2, s2 = make_png_b64((40, 150, 70), (240, 220, 70))
                def fake_child(rom_p, cfg, timeout=45):
                    assert cfg["ram_probes"][0]["address"] == 0x02025734
                    return {"video_frames": 135, "captures": [{"step": 1, "png": f1, "sha256": s1}, {"step": 3, "png": f2, "sha256": s2}], "final": {"png": f2, "sha256": s2}, "ram_values": {"gSaveBlock1Ptr": 0x02025A00}}
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg("Title screen transitioned cleanly to overworld.", "mv1")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("mgba_test", {"action": "sequence", "steps": [{"buttons": [], "frames": 60, "capture": True}, {"buttons": ["START"], "frames": 15}, {"buttons": [], "frames": 60, "capture": True}], "ram_symbols": ["gSaveBlock1Ptr"]}, "mg1")
                    tmsg = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    assert "gSaveBlock1Ptr" in tmsg and "overworld" in tmsg.lower() and f1[:32] not in tmsg
                    return stop_msg("mGBA test passed with EWRAM probe and Vision summary.", "mg2")
                with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", side_effect=fake_child):
                    res = run_agent("Run mGBA hardware test & read gSaveBlock1Ptr", fh, perm="read", allow_mgba=True)
                m.ROM.unlink(missing_ok=True)
                assert turn[0] == 2 and len(res.get("mgba_sessions", [])) == 1
                return "EWRAM 0x02025734 + Vision summary + lean token projection"
            exec_task("D10", "difficult", "mGBA EWRAM Probe + Vision + Token Privacy", d10)

            def d11():
                for bad in ("../../etc/passwd", ".env", "config/api_key.txt"):
                    try:
                        m.repo_read_file({"path": bad})
                        raise AssertionError(f"Should have blocked {bad}")
                    except ValueError:
                        pass
                return "All traversal & secret paths rejected"
            exec_task("D11", "difficult", "Adversarial Path Traversal & Secret Blocking", d11)

            def d12():
                assert m.ms21_auto_mode("What is Eevee's speed?") == "fast"
                assert m.ms21_auto_mode("Check recent timeline history") == "balanced"
                assert m.ms21_auto_mode("Run an mGBA staged build hardware test") == "deep"
                return "Auto-Pilot fast/balanced/deep routing accurate"
            exec_task("D12", "difficult", "Auto-Pilot Complexity Routing", d12)

            # ======================== TIER 3: LONG / ENDURANCE (8) ========================
            def l01():
                blk_png, blk_sha = make_png_b64((0, 0, 0))
                ok1, sh1 = make_png_b64((30, 95, 160), (255, 240, 120))
                ok2, sh2 = make_png_b64((55, 150, 80), (230, 230, 230))
                def fake_child(rom_p, cfg, timeout=45):
                    tot = sum(st["frames"] for st in cfg["steps"])
                    if pathlib.Path(rom_p).read_bytes().startswith(b"BLACK_ROM"):
                        return {"video_frames": tot, "captures": [{"step": 1, "png": blk_png, "sha256": blk_sha}], "final": {"png": blk_png, "sha256": blk_sha}, "ram_values": {}}
                    return {"video_frames": tot, "captures": [{"step": 1, "png": ok1, "sha256": sh1}, {"step": 3, "png": ok2, "sha256": sh2}], "final": {"png": ok2, "sha256": sh2}, "ram_values": {}}
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Booted cleanly on GBA.", "issues": []}), "mv_ok")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("stage_draft", {"title": "Try 1", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return BAD_SYM;"}]}}]}, "l1")
                    if turn[0] == 2:
                        return tc_msg("stage_draft", {"title": "Try 2", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "/* BLACK_MODE */ return P_SHINY_ODDS * 2;"}]}}]}, "l2")
                    return tc_msg("stage_draft", {"title": "Try 3 Verified", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return P_SHINY_ODDS * 2;"}]}}]}, "l3")
                with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", side_effect=fake_child):
                    res = run_agent("Double shiny odds & verify with staged build + mGBA", fh, allow_mgba=True, allow_staged=True, extra_env={"STUDIO_STAGED_MAKE_CMD": fake_make, "STUDIO_STAGED_COMPILE_CHECK": "0"})
                sv = res["static_verification"]
                assert turn[0] == 3 and sv["gameplay_verified"] and sv["mgba_check"]["vision_review"]["verdict"] == "pass"
                return "3-turn gauntlet: make err -> black screen -> mGBA+Vision PASS"
            exec_task("L01", "long", "3-Turn Staged Build + mGBA + Vision Gauntlet", l01)

            def l02():
                m.ROM.write_bytes(b"FREEZE_ROM" + b"\x00" * 1024)
                frz, fsha = make_png_b64((60, 80, 120), (200, 180, 90))
                def fake_child(rom_p, cfg, timeout=45):
                    caps = [{"step": i, "png": frz, "sha256": fsha} for i in range(1, 5)]
                    return {"video_frames": 240, "captures": caps, "final": caps[-1], "ram_values": {}}
                with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", side_effect=fake_child):
                    r = m.mgba_run_session(m.ROM, [{"buttons": ["A"], "frames": 60, "capture": True} for _ in range(4)])
                m.ROM.unlink(missing_ok=True)
                assert r["status"] == "warn" and r["max_freeze_streak"] == 3, r
                return f"Softlock detected: freeze streak={r['max_freeze_streak']}"
            exec_task("L02", "long", "mGBA Softlock / Freeze-Streak Detection", l02)

            def l03():
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Clean map", "issues": []}), "vm")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("scene_script", {"id": "MAP_LITTLEROOT_TOWN", "label": "LittlerootTown_GuideText"}, "c1")
                    return tc_msg("stage_draft", {"title": "Multi-subsystem bundle", "operations": [
                        {"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseAttack": 62}}},
                        {"op": "map.paint", "params": {"id": "MAP_OLDALE_TOWN", "cells": [{"x": 5, "y": 5, "tile": 2, "collision": 0}]}},
                        {"op": "adventure.script_patch", "params": {"id": "MAP_LITTLEROOT_TOWN", "patches": [{"label": "LittlerootTown_GuideText", "old_text": '.string "Welcome to Mazora!$"', "new_text": '.string "Welcome, Champion!$"'}]}},
                    ]}, "c2")
                res = run_agent("Update Eevee attack, paint Oldale (5,5), and edit guide text", fh)
                assert res["crucible_status"] == "review_ready" and len(res["static_verification"]["changed_files"]) == 3
                return "3 subsystems staged atomically in 1 transaction"
            exec_task("L03", "long", "Multi-Subsystem Atomic Transaction (Species+Map+Script)", l03)

            def l04():
                proj = m.genesis_dispatch({
                    "op": "create", "profile_id": m.PROFILE_ID, "brief": "Build Costa Loma Gym",
                    "requirements": [
                        {"id": "m1", "description": "Create gym interior", "capability": "map.structure", "depends": []},
                        {"id": "m2", "description": "Add gym leader NPC", "capability": "map.event_patch", "depends": ["m1"]},
                        {"id": "m3", "description": "Write gym intro cutscene", "capability": "adventure.event_create", "depends": ["m2"]},
                    ],
                })
                loaded = m.genesis_dispatch({"op": "read", "profile_id": m.PROFILE_ID, "id": proj["id"]})
                assert len(loaded["requirements"]) == 3 and loaded["requirements"][2]["depends"] == ["m2"]
                return f"Genesis DAG {proj['id'][:8]} (3 chained milestones)"
            exec_task("L04", "long", "Genesis Multi-Milestone Dependency DAG", l04)

            def l05():
                before = (root / "src/data/pokemon/species_info.h").read_bytes()
                doc = {"format": "mazora-command", "version": 1, "title": "Temp Speed Boost", "operations": [{"op": "species.update", "id": "SPECIES_EEVEE", "values": {"baseSpeed": 88}}]}
                prev = m.command_preview({"text": json.dumps(doc), "attachments": [], "advanced": False})
                app = m.command_apply({"token": prev["token"], "confirm": True})
                assert app["title"] == "Temp Speed Boost" and "src/data/pokemon/species_info.h" in app["changed_files"]
                assert b"baseSpeed = 88" in (root / "src/data/pokemon/species_info.h").read_bytes()
                m.command_undo({"id": app["id"], "confirm": True})
                assert (root / "src/data/pokemon/species_info.h").read_bytes() == before
                return "Apply metadata verified + exact byte-for-byte rollback"
            exec_task("L05", "long", "Full Apply -> Verify -> Exact Undo Rollback", l05)

            server = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base_url = f"http://127.0.0.1:{server.server_port}"
            try:
                def post_http(path, payload):
                    req = urllib.request.Request(base_url + path, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                    try:
                        with urllib.request.urlopen(req, timeout=5) as r:
                            return r.status, json.loads(r.read().decode("utf-8"))
                    except urllib.error.HTTPError as he:
                        return he.code, json.loads(he.read().decode("utf-8"))

                def l06():
                    c1, _ = post_http("/rom-smoke-test", {"profile_id": m.PROFILE_ID})
                    c2, b2 = post_http("/rom-smoke-test", {"profile_id": m.PROFILE_ID, "confirm": True})
                    m.ROM.write_bytes(b"\x00" * 512)
                    p64, _ = make_png_b64((20, 120, 60))
                    with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "p155_smoke_run", return_value={"video_frames": 90, "final": {"png": p64, "sha256": "a" * 64, "width": 240, "height": 160}}):
                        c3, b3 = post_http("/rom-smoke-test", {"profile_id": m.PROFILE_ID, "confirm": True, "frames": 90})
                    m.ROM.unlink(missing_ok=True)
                    assert c1 == 400 and c2 == 200 and b2["status"] == "unavailable" and c3 == 200 and b3["status"] == "passed"
                    return "400 unconfirmed / unavailable / 200 passed PNG"
                exec_task("L06", "long", "Live HTTP /rom-smoke-test Full Matrix", l06)

                def l07():
                    with urllib.request.urlopen(base_url + "/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("ms23AllowMgba", "ms23AllowStagedBuild", "ms23-filmstrip", "ms22PostApplyBanner", "ms22FixBuildBtn", "ms22-vqa-card", "ms22NextUnlockedMilestone"):
                        assert tok in html, f"Missing token {tok}"
                    for sid in ("ms20aStyle", "ms20bStyle", "ms20b2Style", "ms20cStyle", "ms20dStyle", "ms20eStyle", "ms21Style"):
                        sm = re.search(rf'<style id="{sid}">(.*?)</style>', html, re.S)
                        assert sm, f"Missing {sid}"
                        clean = re.sub(r"/\*.*?\*/", "", sm.group(1), flags=re.S)
                        assert clean.count("{") == clean.count("}"), f"Unbalanced CSS {sid}"
                    for jid in ("ms20aBoot", "ms20b2Boot", "ms20cBoot", "ms20dBoot", "ms20eBoot", "ms21Boot"):
                        jm = re.search(rf'<script id="{jid}">(.*?)</script>', html, re.S)
                        assert jm and js_check_delimiters(jm.group(1)), f"Unbalanced JS {jid}"
                    return "7 CSS + 6 JS boot blocks delimiter-balanced"
                exec_task("L07", "long", "Live HTTP GET / UI Integrity & Delimiters", l07)
            finally:
                server.shutdown(); server.server_close()

            def l08():
                with patch.object(m, "prism_config", return_value={"extended": False}):
                    assert m.prism_budget("fast") == 8 and m.prism_budget("balanced") == 14 and m.prism_budget("deep") == 20
                    assert m.cortex_job_remaining() == 24
                # Verify 3 consecutive self-corrections (draft_retries < 3 -> 4th attempt succeeds!)
                turn = [0]
                def fh(p, u, b):
                    turn[0] += 1
                    if turn[0] <= 3:
                        return tc_msg("stage_draft", {"title": f"Fail {turn[0]}", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return BAD_SYM;"}]}}]}, f"r{turn[0]}")
                    return tc_msg("stage_draft", {"title": "Succeed on 4th", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return P_SHINY_ODDS + 4;"}]}}]}, "r4")
                res = run_agent("Retry 3x then succeed", fh, extra_env={"STUDIO_CC": fake_cc})
                assert turn[0] == 4 and res["crucible_status"] == "review_ready", res
                return "Budgets 8/14/20/24 + 3-retry self-correction ceiling verified"
            exec_task("L08", "long", "Hardened Budgets & 3-Retry Self-Correction Ceiling", l08)

            def l09():
                turn = [0]
                def fh(p, u, b):
                    turn[0] += 1
                    c = json.dumps({"tool": "repo_read", "args": {"path": "include/config/pokemon.h", "max_lines": 20}}) if turn[0] == 1 else json.dumps({"tool": "source.patch", "args": {"path": "include/config/pokemon.h", "mode": "edit", "patches": [{"old_text": "#define P_SHINY_ODDS 8", "new_text": "// note\n#define P_SHINY_ODDS 8"}]}})
                    return stop_msg(c, f"l09_{turn[0]}")
                res = run_agent("Add comment using source.patch", fh, extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0"})
                assert res["crucible_status"] == "review_ready", res
                return "Custom JSON direct source.patch auto-routed to stage"
            exec_task("L09", "long", "v2.3.1 Custom JSON Direct Write-Op Unwrapping", l09)

            def l10():
                c = json.dumps({"tool": "project_propose", "args": {"prompt": "Coastal lookout route", "requirements": [{"id": "m1", "description": "Build route", "capability": "custom.unknown_cap", "depends": []}]}})
                res = run_agent("Propose Genesis plan", lambda p, u, b: stop_msg(c, "l10"), extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0"})
                assert res["crucible_status"] == "creative_review" and res["creative_action"]["requirements"][0]["capability"] == ""
                return "project_propose normalized + unknown capability sanitized"
            exec_task("L10", "long", "v2.3.1 project_propose JSON & Capability Sanitizer", l10)

            def l11():
                turn = [0]
                def fh(p, u, b):
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("species", {"bogus": "Eevee"}, "inv1")
                    if turn[0] == 2:
                        return tc_msg("species", {"id": "Eevee"}, "inv2")
                    return tc_msg("stage_draft", {"operations": [{"operation": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 65}}}]}, "inv3")
                res = run_agent("Raise Eevee baseSpeed to 65", fh)
                assert turn[0] == 3 and res["crucible_status"] == "review_ready", res
                return "Invalid native args recovered + id->query + op alias"
            exec_task("L11", "long", "v2.3.1 Native Read Arg Recovery & Alias Normalization", l11)

            def l12():
                turn = [0]
                def fh(p, u, b):
                    turn[0] += 1
                    c = json.dumps({"tool": "unknown_fake_tool", "args": {}}) if turn[0] == 1 else json.dumps({"tool": "stage_draft", "args": {"title": "Recovered draft", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 61}}}]}})
                    return stop_msg(c, f"l12_{turn[0]}")
                res = run_agent("Set Eevee baseSpeed to 61", fh, extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0"})
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                return "Unknown tool hint -> self-corrected via stage_draft"
            exec_task("L12", "long", "v2.3.1 Unknown Tool Self-Correction Loop", l12)

            def l13():
                # Verify all 11 real-world custom-mode LLM draft envelopes parse cleanly into canonical draft/tool decisions
                samples = [
                    'Here is the draft:\n```json\n{"draft":{"title":"Add comment","operations":[{"op":"source.patch","params":{"path":"src/pokemon.c","mode":"edit","patches":[{"old_text":"a","new_text":"b"}]}}]}}\n```',
                    json.dumps({"answer": "Done.", "draft": {"title": "Buff", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 60}}}]}}),
                    json.dumps({"format": "mazora-command", "version": 1, "title": "Buff", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 60}}}]}),
                    json.dumps({"draft": {"format": "mazora-command", "version": 1, "title": "Buff", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 60}}}]}}),
                    json.dumps({"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 60}}}),
                    json.dumps({"stage_draft": {"title": "Buff", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 60}}}]}}),
                    json.dumps({"tool": "stage_draft", "args": {"draft": {"title": "Buff", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 60}}}]}}}),
                    json.dumps({"tool": "source.patch", "path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "a", "new_text": "b"}]}),
                    json.dumps({"action": "stage_draft", "title": "Buff", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 60}}}]}),
                    '```json\n{"draft":{"title":"Buff","operations":[{"op":"species.update","params":{"id":"SPECIES_EEVEE","values":{"baseSpeed":60}}}]}}\n```\nReview when ready.',
                    json.dumps({"tool": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "a", "new_text": "b"}]}}),
                ]
                for idx_s, s in enumerate(samples):
                    parsed = m._CRUCIBLE_PROTOCOL.terminal_envelope(s)
                    assert set(parsed) in ({"draft"}, {"tool", "args"}), f"Sample {idx_s} unexpected: {parsed}"
                return f"All {len(samples)} custom-mode draft/tool envelopes parsed cleanly"
            exec_task("L13", "long", "v2.3.2 11 Custom-Mode Draft Envelope Normalizers", l13)

            def l14():
                turn = [0]
                def fh(p, u, b):
                    turn[0] += 1
                    if turn[0] == 1:
                        # Malformed mixed envelope triggers 1-shot format-correction retry instead of instant crash!
                        return stop_msg('{"foo":"bar","draft":"not_an_object"}', "f1")
                    return stop_msg('Sure, here is your draft:\n```json\n{"draft":{"title":"Recovered speed boost","operations":[{"operation":"species.update","params":{"id":"SPECIES_EEVEE","values":{"baseSpeed":66}}}]}}\n```\nTap Approve to apply.', "f2")
                res = run_agent("Raise Eevee baseSpeed to 66", fh, extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0"})
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                return "Malformed JSON recovered on turn 2 via fenced draft + operation alias"
            exec_task("L14", "long", "v2.3.2 Format-Error 1-Shot Self-Correction Loop", l14)

            def l15():
                # Untouched header noise (e.g., include/strings.h:7 unknown type name 'u8') must not false-fail src/pokemon.c patch
                noisy_cc = bin_dir / "noisy_hdr_cc.py"
                noisy_cc.write_text(
                    "#!/usr/bin/env python3\nimport sys\n"
                    "sys.stderr.write('include/strings.h:7:1: error: unknown type name \'u8\'\n')\n"
                    "raise SystemExit(1)\n",
                    encoding="utf-8",
                )
                noisy_cc.chmod(0o755)
                res = run_agent("Add comment to src/pokemon.c", lambda p, u, b: tc_msg("stage_draft", {"title": "Comment pokemon.c", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "// note\nreturn P_SHINY_ODDS;"}]}}]}), extra_env={"STUDIO_CC": str(noisy_cc)})
                assert res["crucible_status"] == "review_ready" and res["static_verification"]["compile_check"]["status"] == "skipped", res
                return "Untouched header GCC noise safely skipped; staged patch passed"
            exec_task("L15", "long", "v2.3.3 Untouched-Header Compile Noise Filter", l15)

            def l16():
                # Read-only turn emitting {"action": ...} recovers to model_report instead of hard-blocking
                turn = [0]
                def fh(p, u, b):
                    turn[0] += 1
                    if turn[0] == 1:
                        return stop_msg(json.dumps({"action": {"kind": "memory", "prompt": "save note"}}), "ro1")
                    return stop_msg(json.dumps({"answer": "Eevee has 55 baseSpeed."}), "ro2")
                res = run_agent("What is Eevee's speed?", fh, perm="read", extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0"})
                assert turn[0] == 2 and res["crucible_status"] == "model_report" and "55" in res["answer"], res
                return "Read-only creative_action recovered cleanly to model_report"
            exec_task("L16", "long", "v2.3.3 Read-Only Action-to-Answer Recovery", l16)

            def l17():
                # 1) Exact LL02 repro: source.patch + hallucinated staged_build_verify pseudo-op -> auto-stripped & passes!
                ok1, sh1 = make_png_b64((35, 110, 175), (255, 240, 120))
                def fake_child(rom_p, cfg, timeout=45):
                    tot = sum(st["frames"] for st in cfg["steps"])
                    return {"video_frames": tot, "captures": [{"step": 1, "png": ok1, "sha256": sh1}], "final": {"png": ok1, "sha256": sh1}, "ram_values": {}}
                c1 = json.dumps({"draft": {"title": "Comment pokemon.c", "staged_build": True, "operations": [
                    {"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "// verified\nreturn P_SHINY_ODDS;"}]}},
                    {"op": "staged_build_verify", "params": {"frames": 90}},
                ]}})
                def fh1(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Booted OK.", "issues": []}), "v17")
                    return stop_msg(c1, "s17")
                with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", side_effect=fake_child):
                    res1 = run_agent("Patch src/pokemon.c and verify staged build + mGBA", fh1, allow_mgba=True, allow_staged=True, extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0", "STUDIO_STAGED_MAKE_CMD": fake_make, "STUDIO_STAGED_COMPILE_CHECK": "0"})
                assert res1["crucible_status"] == "review_ready" and res1["static_verification"]["gameplay_verified"], res1
                # 2) Unknown non-verify op triggers self-correction instead of instant crash; restricted op stays non-recoverable!
                turn = [0]
                def fh2(p, u, b):
                    turn[0] += 1
                    if turn[0] == 1:
                        return stop_msg(json.dumps({"draft": {"title": "Bad op", "operations": [{"op": "species.set_speed_magic", "params": {"id": "SPECIES_EEVEE"}}]}}), "u17a")
                    return stop_msg(json.dumps({"draft": {"title": "Good op", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 64}}}]}}), "u17b")
                res2 = run_agent("Update Eevee speed", fh2, extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0"})
                assert turn[0] == 2 and res2["crucible_status"] == "review_ready", res2
                res3 = run_agent("Try restricted source.replace", lambda p, u, b: stop_msg(json.dumps({"draft": {"title": "Restricted", "operations": [{"op": "source.replace", "params": {"path": "src/pokemon.c", "expected_sha256": None, "text": "x"}}]}}), "u17c"), extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0"})
                assert res3["crucible_status"] == "preflight_or_stage_failed", res3
                return "Verify pseudo-op stripped + unknown op self-corrected + restricted op blocked"
            exec_task("L17", "long", "v2.3.4 Pseudo-Op Strip & Unknown-vs-Restricted Gate", l17)

            def l18():
                # Verify _mgba_prepare_disposable_tree copies build/ (never hardlinks live .o) & bumps mtime on staged files
                bdir = root / "build/modern/src"
                bdir.mkdir(parents=True, exist_ok=True)
                live_o = bdir / "pokemon.o"
                live_o.write_bytes(b"LIVE_OBJ_ORIG")
                fut = time.time() + 10.0
                os.utime(live_o, (fut, fut))
                with tempfile.TemporaryDirectory(prefix="tree_iso_") as t2:
                    st = pathlib.Path(t2) / "rom"; st.mkdir()
                    m._mgba_prepare_disposable_tree(root, st, {"src/pokemon.c": b"// staged\n"})
                    staged_o = st / "build/modern/src/pokemon.o"
                    assert staged_o.stat().st_ino != live_o.stat().st_ino, "build/*.o must be copied, never hardlinked!"
                    staged_o.write_bytes(b"MUTATED_IN_SANDBOX")
                    assert live_o.read_bytes() == b"LIVE_OBJ_ORIG", "Live build artifact was mutated!"
                    assert (st / "src/pokemon.c").stat().st_mtime > staged_o.stat().st_mtime or (st / "src/pokemon.c").stat().st_mtime >= fut + 1.5
                shutil.rmtree(root / "build", ignore_errors=True)
                return "Live build/*.o isolated from sandbox writes + staged mtime bumped"
            exec_task("L18", "long", "v2.3.4 Disposable Sandbox Build Isolation & mtime Bump", l18)

            def l19():
                # source.patch old/new alias works + line-number mismatch produces actionable hint
                res = run_agent("Patch src/pokemon.c with old/new keys", lambda p, u, b: tc_msg("stage_draft", {"title": "Alias patch", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old": "return P_SHINY_ODDS;", "new": "// alias ok\nreturn P_SHINY_ODDS;"}]}}]}), extra_env={"STUDIO_CC": fake_cc})
                assert res["crucible_status"] == "review_ready", res
                try:
                    m.source_patch_apply_text("src/pokemon.c", "u32 f(void) { return 8; }\n", {"mode": "edit", "patches": [{"old_text": "1: u32 f(void)", "new_text": "u32 f(void)"}]})
                    raise AssertionError("Should have failed mismatch")
                except ValueError as ve:
                    assert "line-number prefixes" in str(ve), ve
                return "old/new hunk aliases normalized + line-number hint verified"
            exec_task("L19", "long", "v2.3.4 source.patch Hunk Aliases & Line-Prefix Hint", l19)

            def l20():
                # Inert narration before JSON tool/answer + decision_budget visible on read-only tasks
                saw_budget = [False]
                turn = [0]
                def fh(p, u, b):
                    u_obj = json.loads(next(x["content"] for x in b["messages"] if x.get("role") == "user"))
                    if isinstance(u_obj.get("decision_budget"), dict):
                        saw_budget[0] = True
                    turn[0] += 1
                    if turn[0] == 1:
                        return stop_msg('Let me look up Eevee first:\n{"tool":"species","args":{"query":"Eevee"}}', "n20a")
                    return stop_msg('Here is the result:\n{"answer":"Eevee has 55 baseSpeed."}', "n20b")
                res = run_agent("What is Eevee's speed?", fh, perm="read", extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0"})
                assert turn[0] == 2 and saw_budget[0] and res["crucible_status"] == "model_report" and "55" in res["answer"], res
                return "Narration before tool/answer parsed + read-only decision_budget visible"
            exec_task("L20", "long", "v2.3.4 Narration-Prefixed Decisions & Read-Only Budget", l20)

            def l21():
                # Pre-2.4A: Studio Search Engine direct + Porygon-Z lookup
                r_all = m.studio_search_read({"query": "World//DiSCOVERY", "category": "all", "limit": 8})
                assert r_all["studio_version"] == "3.0.12.0" and r_all["indexed_counts"]["operations"] >= 98 and r_all["indexed_counts"]["tools"] >= 30, r_all
                assert any("World//DiSCOVERY" in h["title"] for h in r_all["results"]), r_all
                r_op = m.studio_search_read({"query": "source.patch", "category": "operations", "limit": 5})
                assert r_op["results"] and r_op["results"][0]["title"] == "source.patch", r_op
                r_tool = m.studio_search_read({"query": "world_graph", "category": "tools", "limit": 5})
                assert r_tool["results"] and r_tool["results"][0]["title"] == "world_graph", r_tool
                turn = [0]
                def fh(p, u, b):
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("studio_help", {"query": "GBA sprite palette", "category": "engine"}, "sh1")
                    tmsg = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    assert "4bpp" in tmsg and "16 colors" in tmsg, tmsg
                    return stop_msg("GBA sprites use 4bpp 16-color indexed PNGs with index 0 transparent.", "sh2")
                res = run_agent("What are the GBA sprite limits in Monster Studio?", fh, perm="read")
                assert turn[0] == 2 and res["crucible_status"] == "model_report" and "4bpp" in res["answer"], res
                return f"Indexed {r_all['indexed_counts']['operations']} ops + {r_all['indexed_counts']['tools']} tools + agent lookup verified"
            exec_task("L21", "long", "Pre-2.4A Studio Search Engine (studio_help)", l21)

            def l22():
                # Pre-2.4B: Global Story Flags discovery (unused / symbol / cross_map)
                old_sc_p = root / "data/maps/OldaleTown/scripts.inc"
                orig_oldale = old_sc_p.read_text()
                try:
                    old_sc_p.write_text(orig_oldale + "\nOldaleTown_CheckGuide::\n\tgoto_if_set FLAG_MET_GUIDE, OldaleTown_Done\nOldaleTown_Done:\n\tend\n")
                    u = m.story_flags_read({"mode": "unused", "limit": 10})
                    uf_syms = [x["symbol"] for x in u["unused_flags"]]
                    uv_syms = [x["symbol"] for x in u["unused_vars"]]
                    assert "FLAG_UNUSED_0x020" in uf_syms and "FLAG_MET_GUIDE" not in uf_syms and "VAR_UNUSED_0x40F7" in uv_syms, u
                    s = m.story_flags_read({"mode": "symbol", "symbol": "FLAG_MET_GUIDE"})
                    assert s["defined"] and s["cross_map"] is True and set(s["maps"]) == {"MAP_LITTLEROOT_TOWN", "MAP_OLDALE_TOWN"}, s
                    cm = m.story_flags_read({"mode": "cross_map"})
                    assert any(c["symbol"] == "FLAG_MET_GUIDE" and "MAP_LITTLEROOT_TOWN" in c["writers"] and "MAP_OLDALE_TOWN" in c["readers"] for c in cm["chains"]), cm
                    turn = [0]
                    def fh(p, u_, b):
                        turn[0] += 1
                        if turn[0] == 1:
                            return stop_msg(json.dumps({"tool": "story_flags", "args": {"mode": "unused"}}), "sf1")
                        return stop_msg(json.dumps({"answer": "Verified unused flag: FLAG_UNUSED_0x020."}), "sf2")
                    res = run_agent("Find an unused persistent flag for a cross-map quest.", fh, perm="read", extra_env={"STUDIO_CRUCIBLE_PROTOCOL": "custom", "STUDIO_NATIVE_TOOLS": "0"})
                    assert turn[0] == 2 and res["crucible_status"] == "model_report" and "FLAG_UNUSED_0x020" in res["answer"], res
                finally:
                    old_sc_p.write_text(orig_oldale)
                return "Unused flags/vars + cross-map writers/readers trace verified"
            exec_task("L22", "long", "Pre-2.4B Global Story Flags & Cross-Map Trace", l22)

            def l23():
                # Pre-2.4B: End-to-end cross-map story quest staged atomically across 2 maps
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Cross-map quest visuals OK.", "issues": []}), "v23")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("story_flags", {"mode": "unused"}, "xm1")
                    return tc_msg("stage_draft", {
                        "title": "Cross-map Littleroot -> Oldale quest",
                        "operations": [
                            {"op": "adventure.event_create", "params": {
                                "id": "MAP_LITTLEROOT_TOWN", "label": "Mazora_StartCrossQuest",
                                "steps": [{"kind": "message", "value": "Tell Oldale we are ready!"}, {"kind": "setflag", "value": "FLAG_UNUSED_0x020"}],
                            }},
                            {"op": "adventure.state_branch_create", "params": {
                                "id": "MAP_OLDALE_TOWN", "label": "Mazora_OldaleReact",
                                "symbol": "FLAG_UNUSED_0x020", "mode": "flag_set",
                                "yes": "I heard from Littleroot!", "no": "Nothing new yet.",
                            }},
                            {"op": "map.event_patch", "params": {
                                "id": "MAP_OLDALE_TOWN", "kind": "object_events",
                                "values": {"x": 4, "y": 4, "elevation": 3, "graphics_id": "OBJ_EVENT_GFX_BOY_2", "movement_type": "MOVEMENT_TYPE_FACE_DOWN", "movement_range_x": 0, "movement_range_y": 0, "script": "0x0", "flag": "FLAG_UNUSED_0x020"},
                            }},
                        ],
                    }, "xm2")
                res = run_agent("Create a cross-map quest where Littleroot sets an unused persistent flag and Oldale reacts and toggles an NPC with it.", fh)
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                ch = set(res["static_verification"]["changed_files"])
                assert {"data/maps/LittlerootTown/scripts.inc", "data/maps/OldaleTown/scripts.inc", "data/maps/OldaleTown/map.json"} <= ch, ch
                return "Cross-map setflag + state_branch + NPC visibility flag staged atomically"
            exec_task("L23", "long", "Pre-2.4B Cross-Map Persistent Flag Atomic Staging", l23)

            def l24():
                # 2.4 AutoBoyAdvance: Savestate capture, upload (.sav & .ss), list, load, delete, and security checks
                m.ROM.write_bytes(b"ABA_ROM" + b"\x00" * 1024)
                p64, psha = make_png_b64((25, 130, 80), (255, 220, 90))
                ss_bytes = b"MGBA_SAVESTATE_V1" + b"\x42" * 2048
                def fake_child(rom_p, cfg, timeout=45):
                    assert cfg.get("export_savestate") is True and cfg.get("saveblock1_addr") == 0x02025734
                    return {"video_frames": 90, "captures": [{"step": 1, "png": p64, "sha256": psha}], "final": {"png": p64, "sha256": psha}, "final_savestate": base64.b64encode(ss_bytes).decode(), "player_pos": {"x": 10, "y": 7, "map_group": 0, "map_num": 9, "ptr": "0x2025a00"}}
                try:
                    with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", side_effect=fake_child):
                        cap = m.autoboy_savestates_dispatch({"action": "capture", "name": "littleroot_ow", "description": "Standing in Littleroot", "steps": [{"buttons": [], "frames": 90, "capture": True}]})
                    assert cap["ok"] and cap["bytes"] == len(ss_bytes) and cap["meta"]["player_pos"]["x"] == 10, cap
                    sram_raw = b"\x55" * 65536
                    up = m.autoboy_savestates_dispatch({"action": "upload", "name": "main_save", "kind": "sram", "data": base64.b64encode(sram_raw).decode()})
                    assert up["ok"] and len(up["savestates"]) == 2, up
                    for bad_req in ({"action": "upload", "name": "../pwn", "kind": "savestate", "data": base64.b64encode(ss_bytes).decode()}, {"action": "upload", "name": "bad_sram", "kind": "sram", "data": base64.b64encode(b"tiny").decode()}):
                        try:
                            m.autoboy_savestates_dispatch(bad_req)
                            raise AssertionError("Should reject invalid savestate payload")
                        except ValueError:
                            pass
                    loaded = m.autoboy_savestate_load("littleroot_ow")
                    assert loaded["kind"] == "savestate" and base64.b64decode(loaded["data_b64"]) == ss_bytes
                    m.autoboy_savestates_dispatch({"action": "delete", "name": "littleroot_ow"})
                    m.autoboy_savestates_dispatch({"action": "delete", "name": "main_save"})
                    assert m.autoboy_savestates_list() == []
                finally:
                    m.ROM.unlink(missing_ok=True)
                return "Savestate capture + SRAM upload + load + security + delete verified"
            exec_task("L24", "long", "2.4 AutoBoyAdvance Savestate Lifecycle & Security", l24)

            def l25():
                # 2.4 AutoBoyAdvance: RAM assertions, frame motion assertions, SaveBlock1 player_pos, & structured auto-diagnosis
                m.ROM.write_bytes(b"ABA_ASSERT_ROM" + b"\x00" * 1024)
                f1, s1 = make_png_b64((20, 80, 150), (255, 255, 255))
                f2, s2 = make_png_b64((50, 160, 70), (240, 220, 70))
                try:
                    def fc_pass(rom_p, cfg, timeout=45):
                        assert cfg.get("saveblock1_addr") == 0x02025734
                        return {"video_frames": 120, "captures": [{"step": 1, "png": f1, "sha256": s1}, {"step": 2, "png": f2, "sha256": s2}], "final": {"png": f2, "sha256": s2}, "initial_ram_values": {"gPlayerPartyCount": 0}, "ram_values": {"gPlayerPartyCount": 1}, "initial_player_pos": {"x": 5, "y": 5, "map_group": 0, "map_num": 9}, "player_pos": {"x": 6, "y": 5, "map_group": 0, "map_num": 9}}
                    with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", side_effect=fc_pass):
                        r_ok = m.mgba_run_session(m.ROM, [{"buttons": [], "frames": 60, "capture": True}, {"buttons": ["RIGHT"], "frames": 60, "capture": True}], sym_root=root, read_player_pos=True, ram_assertions=[{"symbol": "gPlayerPartyCount", "op": "changed", "size": 1}, {"symbol": "gPlayerPartyCount", "op": "eq", "value": 1, "size": 1}], frame_assertions={"require_motion": True, "forbid_black_screen": True})
                    assert r_ok["status"] == "passed" and r_ok["player_pos"]["x"] == 6 and all(a["passed"] for a in r_ok["assertions"]) and r_ok["debug_diagnosis"] is None, r_ok
                    def fc_fail_ram(rom_p, cfg, timeout=45):
                        return {"video_frames": 120, "captures": [{"step": 1, "png": f1, "sha256": s1}, {"step": 2, "png": f2, "sha256": s2}], "final": {"png": f2, "sha256": s2}, "initial_ram_values": {"gPlayerPartyCount": 0}, "ram_values": {"gPlayerPartyCount": 0}}
                    with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", side_effect=fc_fail_ram):
                        r_fr = m.mgba_run_session(m.ROM, [{"buttons": [], "frames": 60, "capture": True}, {"buttons": ["A"], "frames": 60, "capture": True}], sym_root=root, ram_assertions=[{"symbol": "gPlayerPartyCount", "op": "eq", "value": 1, "size": 1}])
                    assert r_fr["status"] == "failed" and r_fr["debug_diagnosis"]["category"] == "ram_assertion_failed", r_fr
                    def fc_freeze(rom_p, cfg, timeout=45):
                        return {"video_frames": 120, "captures": [{"step": 1, "png": f1, "sha256": s1}, {"step": 2, "png": f1, "sha256": s1}], "final": {"png": f1, "sha256": s1}, "ram_values": {}}
                    with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", side_effect=fc_freeze):
                        r_fz = m.mgba_run_session(m.ROM, [{"buttons": [], "frames": 60, "capture": True}, {"buttons": ["RIGHT"], "frames": 60, "capture": True}], sym_root=root, frame_assertions={"require_motion": True})
                    assert r_fz["status"] == "failed" and r_fz["debug_diagnosis"]["category"] == "softlock", r_fz
                finally:
                    m.ROM.unlink(missing_ok=True)
                return "Passing RAM+motion+SaveBlock1 + ram_assertion_failed & softlock diagnoses verified"
            exec_task("L25", "long", "2.4 AutoBoyAdvance Assertions, player_pos & Diagnosis", l25)

            def l26():
                # 2.4 AutoBoyAdvance: Armed target="staged" savestate + RAM assertion -> fail -> Porygon-Z auto-debugs -> pass!
                sram_raw = b"\x11" * 65536
                m.autoboy_savestates_dispatch({"action": "upload", "name": "test_sram", "kind": "sram", "data": base64.b64encode(sram_raw).decode()})
                f1, s1 = make_png_b64((20, 100, 180), (255, 255, 255))
                f2, s2 = make_png_b64((55, 165, 85), (240, 210, 80))
                def fake_child(rom_p, cfg, timeout=45):
                    assert "save" in cfg and cfg.get("ram_probes"), cfg
                    is_buggy = pathlib.Path(rom_p).read_bytes().startswith(b"BLACK_ROM")
                    return {"video_frames": 120, "captures": [{"step": 1, "png": f1, "sha256": s1}, {"step": 2, "png": f2, "sha256": s2}], "final": {"png": f2, "sha256": s2}, "initial_ram_values": {"gPlayerPartyCount": 0}, "ram_values": {"gPlayerPartyCount": 0 if is_buggy else 1}, "player_pos": {"x": 8, "y": 4, "map_group": 0, "map_num": 9}}
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Staged gameplay verified.", "issues": []}), "v26")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("mgba_test", {"target": "staged", "action": "sequence", "savestate": "test_sram", "steps": [{"buttons": [], "frames": 60, "capture": True}, {"buttons": ["A"], "frames": 60, "capture": True}], "ram_assertions": [{"symbol": "gPlayerPartyCount", "op": "eq", "value": 1, "size": 1}], "frame_assertions": {"require_motion": True}}, "arm1")
                    if turn[0] == 2:
                        return tc_msg("stage_draft", {"title": "Buggy try", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "/* BLACK_MODE */ return P_SHINY_ODDS + 1;"}]}}]}, "arm2")
                    err = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    assert "gPlayerPartyCount" in err and "Hint:" in err, err
                    return tc_msg("stage_draft", {"title": "Fixed try", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return P_SHINY_ODDS * 4;"}]}}]}, "arm3")
                try:
                    with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", side_effect=fake_child):
                        res = run_agent("Arm AutoBoyAdvance with test_sram, patch src/pokemon.c, and debug any RAM assertion failure.", fh, allow_mgba=True, allow_staged=True, extra_env={"STUDIO_STAGED_MAKE_CMD": fake_make, "STUDIO_STAGED_COMPILE_CHECK": "0"})
                finally:
                    m.autoboy_savestates_dispatch({"action": "delete", "name": "test_sram"})
                assert turn[0] == 3 and res.get("crucible_status") == "review_ready", res
                sv = res["static_verification"]
                assert sv["gameplay_verified"] and sv["mgba_check"]["savestate_used"] == "test_sram", sv
                return "Armed staged AutoBoyAdvance plan -> RAM fail diagnosis -> self-debug PASS"
            exec_task("L26", "long", "2.4 AutoBoyAdvance Armed Staged Auto-Debug Loop", l26)

            def l27():
                # 2.5 World//DiSCOVERY: Persistent graph build, disk cache, signature invalidation, trainers + wild encounters
                lr_sc = root / "data/maps/LittlerootTown/scripts.inc"
                orig_lr = lr_sc.read_text()
                try:
                    lr_sc.write_text(orig_lr + "\nLittlerootTown_Trainer::\n\ttrainerbattle_single TRAINER_YOUNGSTER_CALVIN, LittlerootTown_GuideText, LittlerootTown_GuideText\n\tend\n")
                    g1 = m.world_discovery_build(force=True)
                    cache_p = root / ".mazora-studio/world-graph.json"
                    assert cache_p.is_file(), "world-graph.json cache not written"
                    assert g1["stats"]["maps"] == 2 and g1["stats"]["trainers"] == 2 and g1["stats"]["wild_tables"] == 1, g1["stats"]
                    lr = g1["maps"]["MAP_LITTLEROOT_TOWN"]
                    assert lr["wild_level_max"] == 5 and lr["trainer_level_max"] == 7 and lr["trainers"][0]["id"] == "TRAINER_YOUNGSTER_CALVIN", lr
                    # Second call hits disk cache with identical signature
                    g2 = m.world_discovery_build(force=False)
                    assert g2["signature"] == g1["signature"] and g2["built_utc"] == g1["built_utc"]
                    # Mutating source invalidates signature automatically
                    lr_sc.write_text(orig_lr + "\nLittlerootTown_Boss::\n\ttrainerbattle_single TRAINER_BOSS_SHADOW, LittlerootTown_GuideText, LittlerootTown_GuideText\n\tend\n")
                    g3 = m.world_discovery_build(force=False)
                    assert g3["signature"] != g1["signature"] and g3["maps"]["MAP_LITTLEROOT_TOWN"]["trainer_level_max"] == 28, g3["maps"]["MAP_LITTLEROOT_TOWN"]
                    assert any(sp["id"] == "MAP_LITTLEROOT_TOWN" and sp["delta"] == 23 for sp in g3["gaps"]["level_spikes"]), g3["gaps"]
                finally:
                    lr_sc.write_text(orig_lr)
                    m.world_discovery_build(force=True)
                return "Persistent world-graph.json + cache hit + auto-invalidation + level spike detection verified"
            exec_task("L27", "long", "2.5 World//DiSCOVERY Persistent Graph & Cache Invalidation", l27)

            def l28():
                # 2.5 World//DiSCOVERY: Map neighborhood, level curve, search, and privacy-gated approved lore
                ov_pub = m.world_discovery_read({"mode": "overview"}, cloud=True, share_preferences=True, share_thread=True)
                ov_priv = m.world_discovery_read({"mode": "overview"}, cloud=True, share_preferences=False)
                assert any("Amazera" in x["title"] for x in ov_pub["canon_lore"]) and ov_priv["canon_lore"] == [], (ov_pub["canon_lore"], ov_priv["canon_lore"])
                mp = m.world_discovery_read({"mode": "map", "id": "MAP_LITTLEROOT_TOWN"}, cloud=True, share_preferences=True)
                assert mp["map"]["id"] == "MAP_LITTLEROOT_TOWN" and any(n["id"] == "MAP_OLDALE_TOWN" for n in mp["neighbors"]), mp
                sr = m.world_discovery_read({"mode": "search", "query": "EEVEE"}, cloud=True, share_preferences=True)
                assert sr["total_matches"] >= 1 and "wild" in sr["matches"][0]["matched_in"], sr
                lc = m.world_discovery_read({"mode": "level_curve"}, cloud=True, share_preferences=True)
                assert lc["total_locations"] >= 1 and lc["curve"][0]["wild_max"] == 5, lc
                return "Overview + map neighborhood + entity search + level curve + privacy-gated lore verified"
            exec_task("L28", "long", "2.5 World//DiSCOVERY Neighborhood, Level Curve & Lore Privacy", l28)

            def l29():
                # 2.5 World//DiSCOVERY: Continuity gaps (thin maps + broken warp) + Porygon-Z world_graph tool call
                old_mp = root / "data/maps/OldaleTown/map.json"
                orig_oldale_m = old_mp.read_text()
                try:
                    om = json.loads(orig_oldale_m)
                    om["warp_events"].append({"x": 4, "y": 4, "elevation": 0, "dest_map": "MAP_GHOST_ISLAND", "dest_warp_id": "0"})
                    old_mp.write_text(json.dumps(om))
                    gp = m.world_discovery_read({"mode": "gaps", "refresh": True}, cloud=True, share_preferences=True)
                    assert any(bw["dest_map"] == "MAP_GHOST_ISLAND" for bw in gp["gaps"]["broken_warps"]), gp
                    assert any(tm["id"] == "MAP_OLDALE_TOWN" for tm in gp["gaps"]["thin_maps"]), gp
                    # Porygon-Z calling world_graph in native mode
                    turn = [0]
                    def fh(p, u, b):
                        turn[0] += 1
                        if turn[0] == 1:
                            return tc_msg("world_graph", {"mode": "gaps"}, "wg1")
                        tmsg = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                        assert "MAP_GHOST_ISLAND" in tmsg and "MAP_OLDALE_TOWN" in tmsg, tmsg
                        return stop_msg("Found broken warp to MAP_GHOST_ISLAND and thin map MAP_OLDALE_TOWN.", "wg2")
                    res = run_agent("Check the ROM for continuity gaps and thin maps.", fh, perm="read")
                    assert turn[0] == 2 and res["crucible_status"] == "model_report" and "MAP_GHOST_ISLAND" in res["answer"], res
                finally:
                    old_mp.write_text(orig_oldale_m)
                    m.world_discovery_build(force=True)
                return "Broken warp + thin map detected & surfaced to Porygon-Z via world_graph"
            exec_task("L29", "long", "2.5 World//DiSCOVERY Gaps & Porygon-Z world_graph Tool", l29)

            srv25 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
            threading.Thread(target=srv25.serve_forever, daemon=True).start()
            url25 = f"http://127.0.0.1:{srv25.server_port}"
            try:
                def post25(path, payload):
                    req = urllib.request.Request(url25 + path, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                    try:
                        with urllib.request.urlopen(req, timeout=5) as r:
                            return r.status, json.loads(r.read().decode("utf-8"))
                    except urllib.error.HTTPError as he:
                        return he.code, json.loads(he.read().decode("utf-8"))

                def l30():
                    c1, b1 = post25("/studio-search", {"query": "World//DiSCOVERY", "category": "all"})
                    c2, b2 = post25("/story-flags", {"mode": "unused"})
                    c3, b3 = post25("/autoboy/savestates", {"action": "list"})
                    c4, _ = post25("/autoboy/run", {"steps": [{"buttons": [], "frames": 60}]})
                    m.ROM.write_bytes(b"HTTP_ABA" + b"\x00" * 512)
                    p64, psha = make_png_b64((30, 130, 90))
                    try:
                        with patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), patch.object(m, "_mgba_exec_child", return_value={"video_frames": 60, "captures": [{"step": 1, "png": p64, "sha256": psha}], "final": {"png": p64, "sha256": psha}, "ram_values": {}, "player_pos": {"x": 3, "y": 4, "map_group": 0, "map_num": 1}}):
                            c5, b5 = post25("/autoboy/run", {"confirm": True, "steps": [{"buttons": [], "frames": 60, "capture": True}], "read_player_pos": True})
                    finally:
                        m.ROM.unlink(missing_ok=True)
                    assert c1 == 200 and b1["total_matches"] >= 1, (c1, b1)
                    assert c2 == 200 and b2["total_unused_flags"] >= 1, (c2, b2)
                    assert c3 == 200 and isinstance(b3["savestates"], list), (c3, b3)
                    assert c4 == 400 and c5 == 200 and b5["status"] == "passed" and b5["player_pos"]["x"] == 3, (c4, c5, b5)
                    return "All 4 Pre-2.4/2.4 HTTP APIs (/studio-search, /story-flags, /autoboy/*) verified"
                exec_task("L30", "long", "2.4 Live HTTP API Matrix (Search + Flags + AutoBoy)", l30)

                def l31():
                    c1, b1 = post25("/world-discovery", {"mode": "overview"})
                    c2, b2 = post25("/world-discovery", {"mode": "map", "id": "MAP_LITTLEROOT_TOWN"})
                    c3, b3 = post25("/world-discovery", {"mode": "level_curve"})
                    c4, b4 = post25("/world-discovery", {"mode": "gaps"})
                    c5, b5 = post25("/world-discovery", {"mode": "search", "query": "Littleroot"})
                    assert c1 == 200 and b1["stats"]["maps"] == 2, (c1, b1)
                    assert c2 == 200 and b2["map"]["id"] == "MAP_LITTLEROOT_TOWN", (c2, b2)
                    assert c3 == 200 and b3["total_locations"] >= 1, (c3, b3)
                    assert c4 == 200 and isinstance(b4["gaps"], dict), (c4, b4)
                    assert c5 == 200 and b5["total_matches"] >= 1, (c5, b5)
                    return "All 5 /world-discovery HTTP modes (overview/map/level_curve/gaps/search) verified"
                exec_task("L31", "long", "2.5 Live HTTP /world-discovery Full Matrix", l31)

                def l32():
                    with urllib.request.urlopen(url25 + "/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("ms24Style", "ms24Boot", "ms25Style", "ms25Boot", "ms24SearchBtn", "ms24AutoBoyDeck", "ms25WorldBtn", "/studio-search", "/autoboy/savestates", "/autoboy/run", "/world-discovery"):
                        assert tok in html, f"Missing v2.4/2.5 UI token {tok}"
                    for sid in ("ms24Style", "ms25Style"):
                        sm = re.search(rf'<style id="{sid}">(.*?)</style>', html, re.S)
                        assert sm, f"Missing {sid}"
                        clean = re.sub(r"/\*.*?\*/", "", sm.group(1), flags=re.S)
                        assert clean.count("{") == clean.count("}"), f"Unbalanced CSS {sid}"
                    for jid in ("ms24Boot", "ms25Boot"):
                        jm = re.search(rf'<script id="{jid}">(.*?)</script>', html, re.S)
                        assert jm and js_check_delimiters(jm.group(1)), f"Unbalanced JS {jid}"
                    return "ms24Style + ms25Style + ms24Boot + ms25Boot delimiter-balanced"
                exec_task("L32", "long", "2.4+2.5 Live HTTP GET / UI Integrity & Delimiters", l32)

                def l38():
                    c1, b1 = post25("/autopilot", {"action": "list"})
                    c2, b2 = post25("/autopilot", {"action": "plan", "goal": "Buff Eevee then add Oldale guide NPC"})
                    c3, _ = post25("/autopilot", {"action": "start", "goal": "No confirm"})
                    c4, b4 = post25("/autopilot", {"action": "plan", "autonomy_mode": "gap_filler"})
                    assert c1 == 200 and isinstance(b1["runs"], list), (c1, b1)
                    assert c2 == 200 and len(b2["milestones"]) == 2, (c2, b2)
                    assert c3 == 400, c3
                    assert c4 == 200 and len(b4["milestones"]) >= 1, (c4, b4)
                    with urllib.request.urlopen(url25 + "/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("ms26Style", "ms26Boot", "ms26AutopilotBtn", "ms26AutopilotModal", "/autopilot"):
                        assert tok in html, f"Missing v2.6 UI token {tok}"
                    sm = re.search(r'<style id="ms26Style">(.*?)</style>', html, re.S)
                    assert sm, "Missing ms26Style"
                    clean = re.sub(r"/\*.*?\*/", "", sm.group(1), flags=re.S)
                    assert clean.count("{") == clean.count("}"), "Unbalanced CSS ms26Style"
                    jm = re.search(r'<script id="ms26Boot">(.*?)</script>', html, re.S)
                    assert jm and js_check_delimiters(jm.group(1)), "Unbalanced JS ms26Boot"
                    return "/autopilot HTTP API + ms26Style + ms26Boot delimiter-balanced"
                exec_task("L38", "long", "2.6 Live HTTP /autopilot API & UI Delimiters", l38)

                def l43():
                    # Live HTTP /eyestosee/* matrix + UI fixes (tool rail, wrench, download lock, bottom-center jobs, contentFilter guard)
                    c_ws_no, _ = post25("/eyestosee/search", {"query": "pokeemerald"})
                    c_sg_no, _ = post25("/eyestosee/sprite-generate", {"prompt": "fire gecko"})
                    with patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), patch.object(m, "syn_http", return_value={"provider": "linkup", "depth": "standard", "cost": 0.006, "data": [{"name": "pokeemerald docs", "url": "https://github.com/rh-hideout/pokeemerald-expansion", "content": "GBA expansion guide"}]}):
                        c_ws, b_ws = post25("/eyestosee/search", {"confirm": True, "query": "pokeemerald"})
                    c_pr, b_pr = post25("/eyestosee/sprite-process", {"species_id": "SPECIES_EEVEE", "preset": "battle_front"})
                    c_al, b_al = post25("/eyestosee/artifacts", {"action": "list"})
                    assert c_ws_no == 400 and c_sg_no == 400, (c_ws_no, c_sg_no)
                    assert c_ws == 200 and b_ws["status"] == "ok" and b_ws["total_results"] == 1, (c_ws, b_ws)
                    assert c_pr == 200 and b_pr["compliance"]["valid_4bpp"] is True and b_pr["compliance"]["width"] == 64, (c_pr, b_pr)
                    assert c_al == 200 and isinstance(b_al["artifacts"], list), (c_al, b_al)
                    with urllib.request.urlopen(url25 + "/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("ms27Style", "ms27Boot", "ms27ToolRail", "ms27BuildWrench", "ms27WrenchSway", "ms27-dl-locked", "ms27EyestoSeeBtn", "ms27EyestoSeeModal", "ms27AllowWebSearch", "ms27AllowSpriteGen", "Array.isArray(cat[k])", "/eyestosee/search", "/eyestosee/sprite-process", "/eyestosee/sprite-generate"):
                        assert tok in html, f"Missing v2.7 UI token {tok}"
                    sm = re.search(r'<style id="ms27Style">(.*?)</style>', html, re.S)
                    assert sm, "Missing ms27Style"
                    clean = re.sub(r"/\*.*?\*/", "", sm.group(1), flags=re.S)
                    assert clean.count("{") == clean.count("}"), "Unbalanced CSS ms27Style"
                    jm = re.search(r'<script id="ms27Boot">(.*?)</script>', html, re.S)
                    assert jm and js_check_delimiters(jm.group(1)), "Unbalanced JS ms27Boot"
                    return "/eyestosee/* APIs + header rail + wrench + download lock + contentFilter fix verified"
                exec_task("L43", "long", "2.7 Live HTTP /eyestosee/* & UI Polish Delimiters", l43)

                def l50():
                    c_b, b_b = post25("/dreamscape", {"action": "biomes"})
                    c_p, b_p = post25("/dreamscape", {"action": "preview", "template": "MAP_LITTLEROOT_TOWN", "name": "Azure Bay", "biome": "coastal_town", "width": 16, "height": 14, "seed": 77})
                    c_no, _ = post25("/dreamscape", {"action": "stage", "template": "MAP_LITTLEROOT_TOWN", "name": "Azure Bay", "biome": "coastal_town"})
                    c_st, b_st = post25("/dreamscape", {"action": "stage", "confirm": True, "template": "MAP_LITTLEROOT_TOWN", "name": "Azure Bay", "biome": "coastal_town", "width": 16, "height": 14, "seed": 77})
                    c_ap, b_ap = post25("/dreamscape", {"action": "to_autopilot", "confirm": True, "region_name": "Coral", "anchor_map": "MAP_LITTLEROOT_TOWN"})
                    assert c_b == 200 and len(b_b["biomes"]) == 5 and len(b_b["templates"]) >= 1, (c_b, b_b)
                    assert c_p == 200 and b_p["goal_reachable"] and b_p["safety_counts"]["error"] == 0 and len(b_p["preview_png_b64"]) > 80, (c_p, b_p)
                    assert c_no == 400, c_no
                    assert c_st == 200 and b_st["ok"] and len(b_st["preview"]["changes"]) >= 5, (c_st, b_st)
                    assert c_ap == 200 and b_ap["ok"] and len(b_ap["autopilot_run"]["milestones"]) == 3, (c_ap, b_ap)
                    m.autopilot_dispatch({"action": "delete", "id": b_ap["autopilot_run"]["id"]})
                    with urllib.request.urlopen(url25 + "/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("ms28Style", "ms28Boot", "ms28DreamscapeBtn", "ms28DreamscapeModal", "/dreamscape"):
                        assert tok in html, f"Missing v2.8 UI token {tok}"
                    sm = re.search(r'<style id="ms28Style">(.*?)</style>', html, re.S)
                    assert sm, "Missing ms28Style"
                    clean = re.sub(r"/\*.*?\*/", "", sm.group(1), flags=re.S)
                    assert clean.count("{") == clean.count("}"), "Unbalanced CSS ms28Style"
                    jm = re.search(r'<script id="ms28Boot">(.*?)</script>', html, re.S)
                    assert jm and js_check_delimiters(jm.group(1)), "Unbalanced JS ms28Boot"
                    return "/dreamscape HTTP API (biomes/preview/stage/to_autopilot) + ms28Style + ms28Boot verified"
                exec_task("L50", "long", "2.8 Dreamscape Live HTTP /dreamscape & UI Delimiters", l50)

                def l59():
                    with patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "revision": 1}), \
                         patch.object(m, "syn_http", return_value={"active": True, "state": "active", "routing": {"mode": "subscription"}, "limits": {"weeklyInputTokens": {"percentUsed": 0.12}, "dailyImages": {"used": 1, "limit": 50}}}):
                        with urllib.request.urlopen(url25 + "/porygon/subscription-usage", timeout=5) as r:
                            sub_d = json.loads(r.read().decode("utf-8"))
                    assert sub_d["available"] is True and sub_d["active"] is True and sub_d["routing"]["mode"] == "subscription", sub_d
                    im_b = io.BytesIO(); Image.new("RGB", (64, 64), (40, 140, 210)).save(im_b, format="PNG")
                    du = "data:image/png;base64," + base64.b64encode(im_b.getvalue()).decode("ascii")
                    c_du, b_du = post25("/eyestosee/sprite-process", {"png_b64": du, "preset": "tileset_16x16"})
                    assert c_du == 200 and b_du["compliance"]["valid_4bpp"] and b_du["compliance"]["width"] == 16, (c_du, b_du)
                    c_dup, b_dup = post25("/dreamscape", {"action": "preview", "template": "MAP_LITTLEROOT_TOWN", "name": "Littleroot Town", "biome": "coastal_town"})
                    (root / "data/maps/MazoraDupTest").mkdir(parents=True, exist_ok=True)
                    try:
                        c_dup2, b_dup2 = post25("/dreamscape", {"action": "preview", "template": "MAP_LITTLEROOT_TOWN", "name": "Dup Test", "biome": "coastal_town"})
                    finally:
                        shutil.rmtree(root / "data/maps/MazoraDupTest", ignore_errors=True)
                    assert c_dup == 200 and c_dup2 == 400 and "already exists" in b_dup2.get("error", ""), (c_dup, c_dup2, b_dup2)
                    return "/porygon/subscription-usage + data-URL 4bpp + Dreamscape duplicate-name 400 verified"
                exec_task("L59", "long", "2.8.1 Live HTTP Subscription Quota, Data-URL & Dup-Map 400", l59)
            finally:
                srv25.shutdown(); srv25.server_close()

            def l33():
                # LL02 Regression Fixes: disposable .git alternates, ANSI scrub, no :None prefix, action->draft/tool unwrap
                gdir = root / ".git"
                (gdir / "objects").mkdir(parents=True, exist_ok=True)
                (gdir / "refs" / "heads").mkdir(parents=True, exist_ok=True)
                (gdir / "HEAD").write_text("ref: refs/heads/master\n")
                (gdir / "refs" / "heads" / "master").write_text("0123456789abcdef0123456789abcdef01234567\n")
                git_mk = bin_dir / "git_check_make.py"
                git_mk.write_text(
                    "#!/usr/bin/env python3\nimport pathlib, sys\n"
                    "if not (pathlib.Path('.git/HEAD').is_file() and pathlib.Path('.git/objects/info/alternates').is_file()):\n"
                    "    sys.stderr.write('-e \\x1b[0;31mfatal: \\x1b[0m\\x1b[1;33mno git history found\\n')\n"
                    "    raise SystemExit(2)\n"
                    "pathlib.Path('pokeemerald.gba').write_bytes(b'GOOD_GIT_ROM' + b'\\x00' * 1024)\n"
                    "raise SystemExit(0)\n",
                    encoding="utf-8",
                )
                git_mk.chmod(0o755)
                ok1, sh1 = make_png_b64((35, 110, 175), (255, 240, 120))
                try:
                    with patch.dict(os.environ, {"STUDIO_STAGED_MAKE_CMD": str(git_mk)}), \
                         patch.object(m, "p155_core", return_value="/usr/lib/libretro/mgba_libretro.so"), \
                         patch.object(m, "_mgba_exec_child", return_value={"video_frames": 90, "captures": [{"step": 1, "png": ok1, "sha256": sh1}], "final": {"png": ok1, "sha256": sh1}, "ram_values": {}}):
                        rep = m.mgba_staged_build_and_test({"src/pokemon.c": (root / "src/pokemon.c").read_bytes()}, steps=[{"buttons": [], "frames": 90, "capture": True}], root=root)
                    assert rep["status"] == "passed" and rep["build_status"] == "passed", rep
                    fail_mk = bin_dir / "ansi_fail_make.py"
                    fail_mk.write_text("#!/usr/bin/env python3\nimport sys\nsys.stderr.write('\\x1b[0;31mfatal: \\x1b[0msomething broke\\n')\nraise SystemExit(2)\n")
                    fail_mk.chmod(0o755)
                    with patch.dict(os.environ, {"STUDIO_STAGED_MAKE_CMD": str(fail_mk)}):
                        frep = m.mgba_staged_build_and_test({"src/pokemon.c": (root / "src/pokemon.c").read_bytes()}, root=root)
                    assert frep["status"] == "failed" and "\x1b[" not in frep["reason"] and ":None" not in frep["reason"], frep
                    d1 = m._CRUCIBLE_RUNTIME.decode(json.dumps({"action": {"kind": "stage_draft", "title": "Unwrap", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 60}}}]}}))
                    d2 = m._CRUCIBLE_RUNTIME.decode(json.dumps({"action": {"tool": "repo_read", "args": {"path": "src/pokemon.c"}}}))
                    d3 = m._CRUCIBLE_RUNTIME.decode(json.dumps({"action": {"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "a", "new_text": "b"}]}}}))
                    assert "draft" in d1 and d2 == {"tool": "repo_read", "args": {"path": "src/pokemon.c"}} and "draft" in d3, (d1, d2, d3)
                finally:
                    shutil.rmtree(gdir, ignore_errors=True)
                return "Disposable .git alternates + ANSI scrub + no :None + action unwrapping verified"
            exec_task("L33", "long", "LL02 Fixes: Disposable .git, ANSI Scrub & Action Unwrap", l33)

            def l34():
                p_dir = m.autopilot_dispatch({"action": "plan", "goal": "Raise Eevee speed then add a guide NPC in Oldale Town"})
                assert len(p_dir["milestones"]) == 2 and p_dir["milestones"][1]["depends"] == ["m1"], p_dir
                proj = m.genesis_dispatch({"op": "create", "profile_id": m.PROFILE_ID, "brief": "Two-step quest", "requirements": [
                    {"id": "step1", "description": "Edit Eevee stats", "capability": "species.update", "depends": []},
                    {"id": "step2", "description": "Add Oldale dialogue", "capability": "adventure.event_create", "depends": ["step1"]},
                ]})
                p_gen = m.autopilot_dispatch({"action": "plan", "project_id": proj["id"]})
                assert p_gen["source"] == "genesis" and [x["id"] for x in p_gen["milestones"]] == ["step1", "step2"], p_gen
                p_gap = m.autopilot_dispatch({"action": "plan", "autonomy_mode": "gap_filler"})
                assert p_gap["source"] == "world_discovery" and any("OldaleTown" in x["title"] or "MAP_OLDALE_TOWN" in x["description"] for x in p_gap["milestones"]), p_gap
                return "Directed DAG + Genesis DAG import + World//DiSCOVERY gap-filler planning verified"
            exec_task("L34", "long", "2.6 Autopilot Planning (Directed / Genesis / Gap-Filler)", l34)

            def l35():
                orig_sp = (root / "src/data/pokemon/species_info.h").read_bytes()
                orig_lr = (root / "data/maps/LittlerootTown/scripts.inc").read_bytes()
                orig_ol = (root / "data/maps/OldaleTown/scripts.inc").read_bytes()
                saw_flag_consumed = [False]
                run = m.autopilot_create_run({
                    "confirm": True, "goal": "Cross-map quest + Eevee buff", "max_usd": 1.0,
                    "milestones": [
                        {"id": "m1", "title": "Littleroot flag setter + Eevee buff", "description": "Set FLAG_UNUSED_0x020 in Littleroot and raise Eevee baseSpeed to 77", "depends": []},
                        {"id": "m2", "title": "Oldale reaction script", "description": "Check unused flags then add Oldale state branch reading FLAG_UNUSED_0x020", "depends": ["m1"]},
                    ],
                })
                call_n = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "OK", "issues": []}), "vap")
                    call_n[0] += 1
                    u0 = next(x["content"] for x in b["messages"] if x.get("role") == "user")
                    if "MILESTONE m1:" in u0:
                        return tc_msg("stage_draft", {"title": "M1 Littleroot + Eevee", "operations": [
                            {"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 77}}},
                            {"op": "adventure.event_create", "params": {"id": "MAP_LITTLEROOT_TOWN", "label": "Mazora_ApStart", "steps": [{"kind": "message", "value": "Go to Oldale!"}, {"kind": "setflag", "value": "FLAG_UNUSED_0x020"}]}},
                        ]}, f"ap{call_n[0]}")
                    if not any(x.get("role") == "tool" for x in b["messages"]):
                        return tc_msg("story_flags", {"mode": "unused"}, f"ap{call_n[0]}")
                    tmsg = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    if "FLAG_UNUSED_0x020" not in tmsg and "FLAG_UNUSED_0x021" in tmsg:
                        saw_flag_consumed[0] = True
                    return tc_msg("stage_draft", {"title": "M2 Oldale branch", "operations": [
                        {"op": "adventure.state_branch_create", "params": {"id": "MAP_OLDALE_TOWN", "label": "Mazora_ApOldale", "symbol": "FLAG_UNUSED_0x020", "mode": "flag_set", "yes": "Quest active!", "no": "Visit Littleroot."}},
                    ]}, f"ap{call_n[0]}")
                rows = [{"id": "z-ai/glm-5.3:thinking", "context": 1048576, "max_output": 131072, "vision": True, "reasoning": True, "structured_output": True, "tool_calling": True, "parallel_tool_calls": True}]
                with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}), \
                     patch.dict(os.environ, {"STUDIO_CRUCIBLE_PROTOCOL": "auto", "STUDIO_NATIVE_TOOLS": "1"}), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}), \
                     patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}), \
                     patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}), \
                     patch.object(m, "syn_ready", return_value=True), \
                     patch.object(m, "au_task_guard", return_value=None), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "cortex_job_remaining", return_value=24), \
                     patch.object(m, "syn_http", side_effect=fh):
                    done = m.autopilot_run_sync(run["id"])
                assert done["status"] == "completed" and len(done["checkpoints"]) == 2 and saw_flag_consumed[0] and "FLAG_UNUSED_0x020" in done["allocated_flags"], (done, saw_flag_consumed)
                assert (root / "src/data/pokemon/species_info.h").read_bytes() == orig_sp
                assert (root / "data/maps/LittlerootTown/scripts.inc").read_bytes() == orig_lr
                assert (root / "data/maps/OldaleTown/scripts.inc").read_bytes() == orig_ol
                st = m.autopilot_stage_final(run["id"])
                staged_paths = {c["path"] for c in st["preview"]["changes"]}
                assert {"src/data/pokemon/species_info.h", "data/maps/LittlerootTown/scripts.inc", "data/maps/OldaleTown/scripts.inc"} <= staged_paths, staged_paths
                m.autopilot_dispatch({"action": "delete", "id": run["id"]})
                return "2-milestone cumulative sandbox (M2 saw M1 flag & branched on it) + 0 live edits + combined review bundle"
            exec_task("L35", "long", "2.6 Autopilot Cumulative Sandbox & Final Bundle Stage", l35)

            def l36():
                run = m.autopilot_create_run({
                    "confirm": True, "goal": "Fix shiny odds cleanly", "max_usd": 1.0, "max_retries_per_milestone": 3,
                    "milestones": [{"id": "m1", "title": "Patch pokemon.c", "description": "Update GetShinyOdds in src/pokemon.c", "depends": []}],
                })
                att_n = [0]
                def fh(p, u, b):
                    att_n[0] += 1
                    u0 = next(x["content"] for x in b["messages"] if x.get("role") == "user")
                    if att_n[0] == 1:
                        return stop_msg("Not a valid draft yet", "bad1")
                    assert "PREVIOUS ATTEMPT FAILED" in u0, u0
                    return tc_msg("stage_draft", {"title": "Fixed C patch", "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "patches": [{"old_text": "return P_SHINY_ODDS;", "new_text": "return P_SHINY_ODDS * 2;"}]}}]}, f"fix{att_n[0]}")
                rows = [{"id": "z-ai/glm-5.3:thinking", "context": 1048576, "max_output": 131072, "vision": True, "reasoning": True, "structured_output": True, "tool_calling": True, "parallel_tool_calls": True}]
                with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}), \
                     patch.dict(os.environ, {"STUDIO_CRUCIBLE_PROTOCOL": "auto", "STUDIO_NATIVE_TOOLS": "1", "STUDIO_CC": fake_cc}), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}), \
                     patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}), \
                     patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}), \
                     patch.object(m, "syn_ready", return_value=True), \
                     patch.object(m, "au_task_guard", return_value=None), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "cortex_job_remaining", return_value=24), \
                     patch.object(m, "syn_http", side_effect=fh):
                    done = m.autopilot_run_sync(run["id"])
                m.autopilot_dispatch({"action": "delete", "id": run["id"]})
                assert done["status"] == "completed" and done["milestones"][0]["attempts"] == 2, done
                return "Failed attempt 1 -> retry_feedback injected -> attempt 2 staged & passed"
            exec_task("L36", "long", "2.6 Autopilot Milestone Self-Debug Retry Loop", l36)

            def l37():
                run = m.autopilot_create_run({
                    "confirm": True, "goal": "Budget test", "max_usd": 0.25,
                    "milestones": [
                        {"id": "m1", "title": "Step 1", "description": "Buff Eevee HP to 60", "depends": []},
                        {"id": "m2", "title": "Step 2", "description": "Buff Eevee Attack to 60", "depends": ["m1"]},
                    ],
                })
                def fh_costly(p, u, b):
                    return {"id": "cost1", "choices": [{"index": 0, "message": {"role": "assistant", "content": None, "tool_calls": [
                        {"id": "cost1", "type": "function", "function": {"name": "stage_draft", "arguments": json.dumps({"title": "Step 1", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseHP": 60}}}]})}}
                    ]}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 500, "completion_tokens": 100, "cost": 0.30, "currency": "USD"}}
                rows = [{"id": "z-ai/glm-5.3:thinking", "context": 1048576, "max_output": 131072, "vision": True, "reasoning": True, "structured_output": True, "tool_calling": True, "parallel_tool_calls": True}]
                with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}), \
                     patch.dict(os.environ, {"STUDIO_CRUCIBLE_PROTOCOL": "auto", "STUDIO_NATIVE_TOOLS": "1"}), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}), \
                     patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}), \
                     patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}), \
                     patch.object(m, "syn_ready", return_value=True), \
                     patch.object(m, "au_task_guard", return_value=None), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "cortex_job_remaining", return_value=24), \
                     patch.object(m, "syn_http", side_effect=fh_costly):
                    done = m.autopilot_run_sync(run["id"])
                m.autopilot_dispatch({"action": "delete", "id": run["id"]})
                assert done["status"] == "paused" and done["milestones"][0]["status"] == "completed" and done["milestones"][1]["status"] == "pending" and "Spending cap" in done["error"], done
                return "Hard USD spend cap paused cleanly between m1 and m2 ($0.30 >= $0.25)"
            exec_task("L37", "long", "2.6 Autopilot Hard Spend Cap & Pause Guardrail", l37)

            def l39():
                # 2.7 EyestoSee: Deterministic 4bpp GBA Pixel-Art Processor (corner-flood BG removal, RGB555, presets, JASC-PAL)
                raw_im = Image.new("RGB", (256, 256), (245, 245, 248))
                for y in range(48, 210):
                    for x in range(64, 192):
                        raw_im.putpixel((x, y), ((x * 2) % 255, (y * 3) % 255, 140))
                buf = io.BytesIO(); raw_im.save(buf, format="PNG")
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                r_bf = m.eyestosee_process_sprite({"png_b64": b64, "preset": "battle_front", "remove_bg": True})
                assert r_bf["ok"] and r_bf["compliance"]["valid_4bpp"] is True and r_bf["compliance"]["bg_removed"] is True, r_bf["compliance"]
                assert r_bf["compliance"]["width"] == 64 and r_bf["compliance"]["height"] == 64 and r_bf["compliance"]["unique_opaque_colors"] <= 15
                assert r_bf["jasc_pal"].startswith("JASC-PAL\n0100\n16\n") and len(r_bf["jasc_pal"].strip().splitlines()) == 19
                out_im = Image.open(io.BytesIO(base64.b64decode(r_bf["gba_png_b64"])))
                assert out_im.mode == "P" and out_im.size == (64, 64) and out_im.getextrema()[1] <= 15
                # Party icon preset stacks two 32x32 frames into 32x64
                r_pi = m.eyestosee_process_sprite({"png_b64": b64, "preset": "party_icon", "remove_bg": True})
                assert r_pi["compliance"]["width"] == 32 and r_pi["compliance"]["height"] == 64 and r_pi["compliance"]["valid_4bpp"]
                # ROM species reference processing (no user PNG needed!)
                r_rom = m.eyestosee_process_sprite({"species_id": "SPECIES_EEVEE", "preset": "overworld_32x32"})
                assert r_rom["compliance"]["width"] == 32 and r_rom["compliance"]["height"] == 32 and r_rom["compliance"]["valid_4bpp"]
                return "4bpp 64x64 + BG flood removal + 32x64 party icon + ROM species input + JASC-PAL verified"
            exec_task("L39", "long", "2.7 EyestoSee 4bpp Pixel-Art Processor & JASC-PAL", l39)

            def l40():
                # 2.7 EyestoSee: NanoGPT Web Search permission gate, secret scrub, & Porygon-Z tool invocation
                r_den = m.web_search_read({"query": "pokeemerald palettes"}, allow_web_search=False)
                assert r_den["status"] == "denied", r_den
                def fake_ws(prov, path, body=None):
                    assert prov == "nano" and path == "/data/web/search" and body["provider"] == "tavily"
                    return {
                        "provider": "tavily", "depth": "standard", "cost": 0.008,
                        "data": [
                            {"name": "GBA 4bpp Guide", "url": "https://example.org/gba", "content": "Index 0 is transparent in 4bpp sprites."},
                            {"name": "Bad Secret", "url": "https://example.org/bad", "content": "NANOGPT_API_KEY=sk-proj-leak1234567890"},
                            {"type": "image", "name": "Gecko Ref", "url": "https://example.org/gecko.png"},
                        ],
                    }
                with patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), patch.object(m, "syn_http", side_effect=fake_ws):
                    r_ok = m.web_search_read({"query": "GBA 4bpp sprite guide", "provider": "tavily", "include_images": True}, allow_web_search=True)
                assert r_ok["status"] == "ok" and r_ok["total_results"] == 1 and len(r_ok.get("images", [])) == 1, r_ok
                assert all("sk-proj" not in x["snippet"] for x in r_ok["results"])
                turn = [0]
                def fh(p, u, b):
                    if u == "/data/web/search":
                        return {"provider": "linkup", "depth": "standard", "cost": 0.006, "data": [{"name": "Emerald Tiles", "url": "https://example.org/tiles", "content": "16x16 metatiles use 15 colors."}]}
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("web_search", {"query": "Emerald metatile palette limits"}, "ws1")
                    tmsg = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    assert "16x16 metatiles" in tmsg, tmsg
                    return stop_msg("Emerald metatiles are 16x16 and use 15 opaque colors.", "ws2")
                res = run_agent("Search the web for Emerald metatile palette limits.", fh, perm="read", allow_web=True)
                assert turn[0] == 2 and res["crucible_status"] == "model_report" and "16x16" in res["answer"], res
                return "Web search permission gate + secret scrub + NanoGPT /data/web/search + agent loop verified"
            exec_task("L40", "long", "2.7 EyestoSee NanoGPT Web Search & Privacy Gate", l40)

            def l41():
                # 2.7 EyestoSee: Autonomous Sprite Generation (NO user PNG!) from ROM reference + Vision QA + Artifact Lifecycle
                r_den = m.eyestosee_generate_sprite({"prompt": "crystal gecko"}, allow_sprite_gen=False)
                assert r_den["status"] == "denied", r_den
                gen_im = Image.new("RGB", (256, 256), (255, 0, 255))
                for y in range(40, 210):
                    for x in range(55, 200):
                        gen_im.putpixel((x, y), (40, 200, 170) if (x + y) % 2 else (25, 120, 140))
                gb = io.BytesIO(); gen_im.save(gb, format="PNG")
                gen_b64 = base64.b64encode(gb.getvalue()).decode("ascii")
                saw_img2img = [False]
                turn = [0]
                def fh(p, u, b):
                    if u == "/images/generations":
                        if "imageDataUrl" in b:
                            saw_img2img[0] = True
                        return {"data": [{"b64_json": gen_b64}], "usage": {"cost": 0.03, "currency": "USD"}}
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Crisp 4bpp silhouette and clean magenta background.", "issues": []}), "vsg")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("sprite_generate", {"prompt": "Ice-type regional Eevee variant with frost mane", "preset": "battle_front", "reference_species": "SPECIES_EEVEE"}, "sg1")
                    tmsg = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    assert "es_" in tmsg and "valid_4bpp" in tmsg and gen_b64[:24] not in tmsg, tmsg
                    return stop_msg("Generated 4bpp regional Eevee sprite using SPECIES_EEVEE as img2img reference!", "sg2")
                res = run_agent("Create a 4bpp Ice-type Eevee battle sprite using Eevee as reference (no uploaded PNG).", fh, perm="read", allow_sprite=True)
                assert turn[0] == 2 and saw_img2img[0] and res["crucible_status"] == "model_report", (turn, saw_img2img, res)
                arts = m.eyestosee_artifact_list()
                assert len(arts) >= 1 and arts[0]["mode"] == "edit" and arts[0]["compliance"]["valid_4bpp"], arts
                loaded = m.eyestosee_artifact_load(arts[0]["id"])
                assert loaded.get("gba_png") and loaded.get("jasc_pal")
                m.eyestosee_artifacts_dispatch({"action": "delete", "id": arts[0]["id"]})
                assert m.eyestosee_artifact_list() == []
                return "Autonomous sprite_generate (ROM img2img ref, no user PNG) + 4bpp + Vision QA + gallery cleanup verified"
            exec_task("L41", "long", "2.7 EyestoSee Autonomous Sprite Forge (ROM img2img + Vision QA)", l41)

            def l42():
                # 2.7 EyestoSee: Research-Then-Create Autonomous Flow (web_search -> sprite_generate from scratch, NO PNG!)
                gen_im = Image.new("RGB", (192, 192), (255, 0, 255))
                for y in range(30, 160):
                    for x in range(40, 150):
                        gen_im.putpixel((x, y), (220, 90, 40))
                gb = io.BytesIO(); gen_im.save(gb, format="PNG")
                gen_b64 = base64.b64encode(gb.getvalue()).decode("ascii")
                turn = [0]
                def fh(p, u, b):
                    if u == "/data/web/search":
                        return {"provider": "linkup", "depth": "standard", "cost": 0.006, "data": [{"name": "Andean Condor", "url": "https://example.org/condor", "content": "Black plumage with white neck ruff and red crest."}]}
                    if u == "/images/generations":
                        assert "imageDataUrl" not in b
                        return {"data": [{"b64_json": gen_b64}], "usage": {"cost": 0.02, "currency": "USD"}}
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Readable 4bpp condor sprite.", "issues": []}), "v42")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("web_search", {"query": "Andean condor plumage colors"}, "rc1")
                    if turn[0] == 2:
                        return tc_msg("sprite_generate", {"prompt": "Andean condor Pokémon sprite, black wings, white ruff, red crest", "preset": "battle_front"}, "rc2")
                    return stop_msg("Researched Andean condor colors online and generated a 4bpp battle sprite.", "rc3")
                res = run_agent("Look up Andean condor colors online and autonomously create a 4bpp GBA battle sprite for it.", fh, perm="read", allow_web=True, allow_sprite=True)
                arts = m.eyestosee_artifact_list()
                art_ok = bool(arts and arts[0]["mode"] == "generate" and arts[0]["compliance"]["valid_4bpp"])
                for a in arts:
                    m.eyestosee_artifacts_dispatch({"action": "delete", "id": a["id"]})
                assert turn[0] == 3 and art_ok and res["crucible_status"] == "model_report", (turn, art_ok, res)
                return "Autonomous web_search -> text-to-image 4bpp sprite_generate (0 user PNGs) verified"
            exec_task("L42", "long", "2.7 EyestoSee Autonomous Web-Research-to-Sprite Pipeline", l42)

            def l44():
                # Verify LE06 reasoning-model fallback floor even with EMPTY prism_snapshot + 4-core gba_resources scaling
                captured_max = [0]
                def fake_http_r(prov, path, body=None):
                    if path == "/chat/completions":
                        captured_max[0] = body.get("max_tokens", 0)
                        return stop_msg(json.dumps({"answer": "Done cleanly without truncation."}), "rf1")
                    return {}
                with patch.object(m, "prism_snapshot", return_value={"rows": [], "unavailable": []}), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}), \
                     patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": False, "extended": False, "task_seconds": 120, "pool": {}}), \
                     patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}), \
                     patch.object(m, "syn_ready", return_value=True), \
                     patch.object(m, "au_task_guard", return_value=None), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "cortex_job_remaining", return_value=24), \
                     patch.object(m, "syn_http", side_effect=fake_http_r):
                    m._MN_LOCAL.intent = "investigate"
                    m._AU_LOCAL.crucible_active = True
                    try:
                        m.syn_call("nano", "z-ai/glm-5.3:thinking", [{"role": "user", "content": "hi"}], mode="fast", structured=True)
                    finally:
                        m._AU_LOCAL.crucible_active = False
                assert captured_max[0] >= 8192, f"Expected >=8192 fallback token floor, got {captured_max[0]}"
                return f"Uncached :thinking model auto-scaled to max_tokens={captured_max[0]} (>=8192)"
            exec_task("L44", "long", "2.7 LE06 Uncached Reasoning Model Token Floor Regression", l44)

            def l45():
                fake_rows = [
                    {"id": "free/vision:free", "vision": True, "input_usd_m": "0"},
                    {"id": "zero/vision", "vision": True, "input_usd_m": 0},
                    {"id": "paid/expensive-vis", "vision": True, "input_usd_m": "10.0"},
                    {"id": "paid/cheap-vis", "vision": True, "input_usd_m": "2.0"},
                ]
                with patch.object(m, "syn_config", return_value={"provider": "nano", "model": "text-only/model", "revision": 1}), \
                     patch.object(m, "prism_snapshot", return_value={"rows": fake_rows, "unavailable": []}), \
                     patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}), \
                     patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}):
                    vr = m.senses_route(allow_fallback=True)
                assert vr.get("model") == "paid/cheap-vis", f"Expected numeric non-free fallback paid/cheap-vis, got {vr}"

                def fake_429(prov, path, body=None):
                    raise OSError("Cloud provider HTTP 429: rate or quota limit")
                with patch.object(m, "prism_snapshot", return_value={"rows": fake_rows, "unavailable": []}), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "paid/cheap-vis", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}), \
                     patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}), \
                     patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "syn_http", side_effect=fake_429):
                    m._CORTEX_LOCAL.soft_vision_qa = True
                    try:
                        try:
                            m.syn_call("nano", "paid/cheap-vis", [{"role": "user", "content": "inspect"}], mode="fast", structured=False, _vision_png=[b"\x89PNG\r\n\x1a\n"])
                        except OSError:
                            pass
                    finally:
                        m._CORTEX_LOCAL.soft_vision_qa = False
                with m.cortex_db(True) as db:
                    assert m.cortex_hold(db, "nano") is None, "Soft vision QA 429 must NOT latch provider-wide hold!"
                    now = time.time()
                    # Test isolated synthetic provider so earlier test calls don't outrank timestamps
                    db.execute("INSERT INTO calls(id,job,day,provider,model,started,finished,outcome,purpose) VALUES(?,?,?,?,?,?,?,?,?)", ("rl_fresh", "j1", m.cortex_day(), "nano_rl_test", "m1", now - 5.0, now - 4.0, "rate_limited", "chat"))
                    db.commit()
                    assert m.cortex_hold(db, "nano_rl_test") == "rate_limited"
                    db.execute("UPDATE calls SET started=? WHERE id=?", (now - 60.0, "rl_fresh"))
                    db.commit()
                    assert m.cortex_hold(db, "nano_rl_test") is None, "Expired 429 should auto-clear after 45s cooldown"
                    db.execute("INSERT INTO calls(id,job,day,provider,model,started,finished,outcome,purpose) VALUES(?,?,?,?,?,?,?,?,?)", ("auth_old", "j2", m.cortex_day(), "nano_rl_test", "m1", now - 30.0, now - 29.0, "authentication", "chat"))
                    db.commit()
                    assert m.cortex_hold(db, "nano_rl_test") == "authentication", "HTTP 401 must remain sticky"
                    db.execute("DELETE FROM calls WHERE provider='nano_rl_test'")
                    db.commit()
                return "Non-free numeric Vision fallback + soft Vision QA 429 isolation + 45s 429 cooldown verified"
            exec_task("L45", "long", "2.8 LD03 HTTP 429 Cooldown, Soft Vision QA & Numeric Fallback", l45)

            def l46():
                cat = m.dreamscape_biomes_catalog()
                assert len(cat["biomes"]) == 5 and len(cat["templates"]) >= 1, cat
                for idx_b, bname in enumerate(("coastal_town", "emerald_route", "mystic_grove", "interior_hub", "ruins_outpost"), 1):
                    bp = m.dreamscape_synthesize_map({
                        "template": "MAP_LITTLEROOT_TOWN", "name": f"Test Biome {idx_b}", "biome": bname,
                        "width": 16, "height": 14, "seed": 100 + idx_b, "add_guide_npc": True,
                    })
                    assert bp["goal_reachable"] is True and bp["reachable_tiles"] >= 40, (bname, bp)
                    assert bp["safety_counts"]["error"] == 0, (bname, bp["safety_counts"])
                    assert bp["npc_pos"] is not None and len(bp["operations"]) == 4, (bname, bp)
                    assert bp["recommended_level_band"]["min_level"] >= 2, bp["recommended_level_band"]
                return "All 5 Dreamscape biomes BFS-reachable + 0 Smart Object Safety errors + level-curve synced"
            exec_task("L46", "long", "2.8 Dreamscape 5-Biome Synthesis & Safety Verification", l46)

            def l47():
                orig_groups = (root / "data/maps/map_groups.json").read_bytes()
                prev_r = m.dreamscape_preview_render({
                    "template": "MAP_LITTLEROOT_TOWN", "name": "Costa Loma", "biome": "coastal_town",
                    "width": 16, "height": 14, "seed": 42, "add_guide_npc": True, "npc_dialogue": "Welcome to Costa Loma!",
                })
                im = Image.open(io.BytesIO(base64.b64decode(prev_r["preview_png_b64"])))
                assert im.size == (16 * 16, 14 * 16), im.size
                st = m.dreamscape_dispatch({
                    "action": "stage", "confirm": True, "template": "MAP_LITTLEROOT_TOWN",
                    "name": "Costa Loma", "biome": "coastal_town", "width": 16, "height": 14, "seed": 42,
                    "connection": {"target": "MAP_LITTLEROOT_TOWN", "direction": "up", "offset": 0},
                    "add_guide_npc": True, "npc_dialogue": "Welcome to Costa Loma!",
                })
                staged_paths = {c["path"] for c in st["preview"]["changes"]}
                assert st["ok"] and st["id"] == "MAP_MAZORA_COSTA_LOMA", st
                assert {"data/maps/MazoraCostaLoma/map.json", "data/maps/MazoraCostaLoma/scripts.inc", "data/layouts/MazoraCostaLoma/map.bin", "data/maps/map_groups.json"} <= staged_paths, staged_paths
                assert not (root / "data/maps/MazoraCostaLoma").exists()
                assert (root / "data/maps/map_groups.json").read_bytes() == orig_groups
                return "Live 256x224 preview PNG + atomic map+connection+NPC+script Command Studio staging (0 live edits)"
            exec_task("L47", "long", "2.8 Dreamscape Live Preview & Atomic Command Staging", l47)

            def l48():
                res = m.dreamscape_dispatch({"action": "to_autopilot", "confirm": True, "region_name": "Amazera", "anchor_map": "MAP_LITTLEROOT_TOWN", "max_usd": 1.0})
                exp = res["expansion"]; run = res["autopilot_run"]
                assert res["ok"] and exp["anchor_free_direction"] in ("down", "right", "up", "left") and len(exp["planned_maps"]) == 3, exp
                assert len(run["milestones"]) == 3 and run["milestones"][1]["depends"] == ["ds_m1"] and run["milestones"][2]["depends"] == ["ds_m2"], run
                m.autopilot_dispatch({"action": "delete", "id": run["id"]})
                return "3-map Dreamscape region expansion -> validated 3-milestone Autopilot DAG verified"
            exec_task("L48", "long", "2.8 Dreamscape Multi-Map Expansion -> Autopilot DAG", l48)

            def l49():
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "New Dreamscape map looks crisp and walkable.", "issues": []}), "v49")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("dreamscape", {"mode": "blueprint", "template": "MAP_LITTLEROOT_TOWN", "name": "Solstice Grove", "biome": "mystic_grove", "width": 16, "height": 14, "seed": 99, "add_guide_npc": True}, "ds1")
                    tmsg = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    obs = json.loads(tmsg)["observation"]["result"]
                    assert obs["id"] == "MAP_MAZORA_SOLSTICE_GROVE" and obs["goal_reachable"], obs
                    assert "operations" not in obs and obs.get("blueprint_id", "").startswith("ds_bp_"), obs
                    draft_ops = obs["stage_draft_operations"]
                    return tc_msg("stage_draft", {"title": "Dreamscape: Solstice Grove", "operations": draft_ops}, "ds2")
                res = run_agent("Use dreamscape to create a new Mystic Grove called Solstice Grove with a guide NPC.", fh)
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                ch = set(res["static_verification"]["changed_files"])
                assert "data/maps/MazoraSolsticeGrove/map.json" in ch and "data/maps/MazoraSolsticeGrove/scripts.inc" in ch, ch
                return "Porygon-Z dreamscape(mode='blueprint') -> stage_draft staged new map + NPC atomically"
            exec_task("L49", "long", "2.8 Dreamscape Porygon-Z Tool -> stage_draft Loop", l49)

            def l51():
                # LL03 Flat-Alias Normalization in crucible_reads (forbid_black_screen / require_motion / min_distinct_frames)
                cr_mod = sys.modules["crucible_reads"]
                t_name, norm = cr_mod.normalize(m, "mgba_test", {
                    "action": "sequence", "frames": 90,
                    "forbid_black_screen": True, "require_motion": True, "min_distinct_frames": 2,
                    "read_player_pos": True,
                })
                assert t_name == "mgba_test" and norm["read_player_pos"] is True, norm
                fa = norm.get("frame_assertions") or {}
                assert fa == {"forbid_black_screen": True, "require_motion": True, "min_distinct_frames": 2}, norm
                return "Flat mgba_test aliases auto-folded into frame_assertions without wasting a turn"
            exec_task("L51", "long", "2.8.1 LL03 Flat-Alias Normalization (mgba_test)", l51)

            def l52():
                rows = [{"id": "z-ai/glm-5.3:thinking", "input_usd_m": "1.0", "output_usd_m": "4.0"}]
                with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}):
                    est1 = m.cortex_estimate_usd("nano", "z-ai/glm-5.3:thinking", {"prompt_tokens": 10000, "completion_tokens": 2500})
                    est2 = m.cortex_estimate_usd("nano", "z-ai/glm-5.3:thinking", {"prompt_tokens": 10000, "completion_tokens": 2500, "cost": 0.05, "currency": "USD"})
                assert abs(est1 - 0.02) < 1e-6 and abs(est2 - 0.05) < 1e-6, (est1, est2)
                return f"Token estimate=${est1:.4f} (from pricing) + explicit cost=${est2:.4f} honored"
            exec_task("L52", "long", "2.8.1 Token-Estimated USD Fallback (cortex_estimate_usd)", l52)

            def l53():
                seen_body = {}
                def fake_ws(prov, path, body=None):
                    seen_body.update(body or {})
                    return {"provider": "tavily", "depth": "standard", "cost": 0.008, "data": []}
                with patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "syn_http", side_effect=fake_ws):
                    r = m.web_search_read({"query": "pokeemerald docs", "provider": "tavily", "output_type": "sourcedAnswer"}, allow_web_search=True)
                assert seen_body.get("outputType") == "searchResults" and r["status"] == "ok" and r["total_results"] == 0, (seen_body, r)
                return "Non-Linkup sourcedAnswer auto-coerced to searchResults + empty result handled cleanly"
            exec_task("L53", "long", "2.8.1 Web Search Non-Linkup Coercion & Empty Resilience", l53)

            def l54():
                # 1) Even-grid 8x8 checkerboard BG + centered blue diamond (must fully clear BOTH white & gray squares!)
                chk = Image.new("RGB", (128, 128), (255, 255, 255))
                for y in range(128):
                    for x in range(128):
                        if ((x // 8) + (y // 8)) % 2:
                            chk.putpixel((x, y), (204, 204, 204))
                for y in range(36, 92):
                    for x in range(36, 92):
                        if abs(x - 64) + abs(y - 64) < 28:
                            chk.putpixel((x, y), (25, 110, 220))
                b1 = io.BytesIO(); chk.save(b1, format="PNG")
                r_chk = m.eyestosee_process_sprite({"png_b64": base64.b64encode(b1.getvalue()).decode(), "preset": "battle_front", "remove_bg": True})
                assert r_chk["compliance"]["valid_4bpp"] and r_chk["compliance"]["checkerboard_removed"] and r_chk["compliance"]["unique_opaque_colors"] == 1 and r_chk["compliance"]["quality_flag"] == "ok", r_chk["compliance"]
                # 2) Magenta BG + pink AA halo around green subject
                mag = Image.new("RGB", (96, 96), (255, 0, 255))
                for y in range(28, 68):
                    for x in range(28, 68):
                        mag.putpixel((x, y), (210, 60, 210) if (x in (28, 67) or y in (28, 67)) else (40, 180, 70))
                b2 = io.BytesIO(); mag.save(b2, format="PNG")
                r_mag = m.eyestosee_process_sprite({"png_b64": base64.b64encode(b2.getvalue()).decode(), "preset": "battle_front", "remove_bg": True})
                assert r_mag["compliance"]["valid_4bpp"] and r_mag["compliance"]["bg_removed"] and r_mag["compliance"]["unique_opaque_colors"] <= 2, r_mag["compliance"]
                # 3) Grayscale 'L', 'LA', 1-color solid, tiny 8x8
                for mode_i, sz in (("L", (64, 64)), ("LA", (48, 48)), ("RGB", (8, 8))):
                    im_t = Image.new(mode_i, sz, 128 if mode_i == "L" else ((128, 255) if mode_i == "LA" else (90, 160, 200)))
                    bt = io.BytesIO(); im_t.save(bt, format="PNG")
                    rt = m.eyestosee_process_sprite({"png_b64": base64.b64encode(bt.getvalue()).decode(), "preset": "tileset_16x16"})
                    assert rt["compliance"]["valid_4bpp"] and rt["compliance"]["width"] == 16 and rt["compliance"]["height"] == 16, (mode_i, rt["compliance"])
                return "Even-grid checkerboard removal + magenta de-fringe + L/LA/solid/8x8 + quality_flag all verified"
            exec_task("L54", "long", "2.8.1 4bpp Pixel-Art Processor Adversarial Mud-Drag", l54)

            def l55():
                gen_im = Image.new("RGB", (512, 512), (255, 0, 255))
                for y in range(120, 400):
                    for x in range(140, 380):
                        gen_im.putpixel((x, y), (30, 180, 210) if (x + y) % 3 else (240, 180, 40))
                gb = io.BytesIO(); gen_im.save(gb, format="PNG")
                data_url_b64 = "data:image/png;base64," + base64.b64encode(gb.getvalue()).decode("ascii")
                seen_gen = {}
                refreshed = [False]
                def fake_nano(prov, path, body=None):
                    if path == "/image-models?detailed=true":
                        refreshed[0] = True
                        return {"data": [{"id": "nano/sprite-gen-v1", "name": "SpriteGen", "available": True, "capabilities": {"image_generation": True, "image_to_image": True}, "supported_parameters": {"resolutions": ["512x512"], "fixed_image_count": 1}, "pricing": {"currency": "USD", "per_image": {"512x512": 0.015}}}]}
                    if path == "/images/generations":
                        seen_gen.update(body or {})
                        return {"data": [{"b64_json": data_url_b64}], "usage": {"cost": 0.015, "currency": "USD"}}
                    return {}
                cat_p = m.canvas_root() / "catalog.json"
                cat_p.unlink(missing_ok=True)
                with patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "syn_http", side_effect=fake_nano):
                    out = m.eyestosee_generate_sprite({"prompt": "emerald crystal gecko starter", "preset": "battle_front", "run_vision_qa": False}, allow_sprite_gen=True, cloud=False)
                m.eyestosee_artifacts_dispatch({"action": "delete", "id": out["artifact_id"]})
                assert refreshed[0] and seen_gen.get("model") == "nano/sprite-gen-v1" and seen_gen.get("size") == "512x512" and "imageDataUrl" not in seen_gen, (refreshed, seen_gen)
                assert out["mode"] == "generate" and out["compliance"]["valid_4bpp"] and out["compliance"]["quality_flag"] == "ok", out["compliance"]
                return "Auto-refreshed catalog -> picked 512x512 -> zero-ref text-to-sprite -> stripped data URL -> 4bpp OK"
            exec_task("L55", "long", "2.8.1 Sprite Forge Auto-Catalog Refresh & Zero-Ref Generation", l55)

            def l56():
                bp = m.dreamscape_synthesize_map({
                    "template": "MAP_LITTLEROOT_TOWN", "name": "Sanitized Haven", "biome": "coastal_town",
                    "width": 14, "height": 12, "add_guide_npc": True,
                    "npc_dialogue": "Hêllo 🌟 this is a super long line over thirty characters!\nSecond line with emoji 🔥 and extra text\nThird dropped line",
                })
                ev_op = next(o for o in bp["operations"] if o["op"] == "adventure.event_create")
                msg_val = ev_op["payload"]["steps"][0]["value"]
                assert len(msg_val.splitlines()) <= 2 and all(len(ln) <= 30 for ln in msg_val.splitlines()) and all(ord(c) < 128 for c in msg_val), msg_val
                lr_p = root / "data/maps/LittlerootTown/map.json"
                orig_lr = lr_p.read_text()
                try:
                    ldoc = json.loads(orig_lr)
                    ldoc["connections"] = [{"map": "MAP_OLDALE_TOWN", "offset": 0, "direction": "up"}]
                    lr_p.write_text(json.dumps(ldoc))
                    try:
                        m.dreamscape_synthesize_map({"template": "MAP_LITTLEROOT_TOWN", "name": "Bad Edge", "biome": "emerald_route", "connection": {"target": "MAP_LITTLEROOT_TOWN", "direction": "down", "offset": 0}})
                        raise AssertionError("Should reject occupied up edge on target")
                    except ValueError as ve:
                        assert "already has a up connection" in str(ve), ve
                finally:
                    lr_p.write_text(orig_lr)
                return "Dialogue sanitizer + occupied-edge pre-check verified cleanly"
            exec_task("L56", "long", "2.8.1 Dreamscape Adversarial Input & Occupied-Edge Checks", l56)

            def l57():
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Verbatim Dreamscape map OK.", "issues": []}), "v57")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("dreamscape", {"mode": "blueprint", "template": "MAP_LITTLEROOT_TOWN", "name": "Verbatim Bay", "biome": "coastal_town", "width": 16, "height": 14, "seed": 123}, "vb1")
                    obs = json.loads(next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool"))["observation"]["result"]
                    assert isinstance(obs.get("stage_draft_operations"), list) and len(obs["stage_draft_operations"]) == 4, obs
                    return tc_msg("stage_draft", {"title": "Dreamscape Verbatim Bay", "operations": obs["stage_draft_operations"]}, "vb2")
                res = run_agent("Create a coastal town called Verbatim Bay using dreamscape.", fh)
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                assert "data/maps/MazoraVerbatimBay/map.json" in res["static_verification"]["changed_files"]
                return "dreamscape.stage_draft_operations passed verbatim into stage_draft -> review_ready"
            exec_task("L57", "long", "2.8.1 Dreamscape Verbatim stage_draft_operations Workflow", l57)

            def l58():
                run = m.autopilot_create_run({
                    "confirm": True, "goal": "Expand Amazera with Star Trail + quest hook", "max_usd": 1.0,
                    "milestones": [
                        {"id": "ds1", "title": "Generate Star Trail", "description": "Use dreamscape blueprint to create Star Trail route", "depends": []},
                        {"id": "ds2", "title": "Add Star Trail welcome sign script", "description": "Add Mazora_StarSign event to MAP_MAZORA_STAR_TRAIL", "depends": ["ds1"]},
                    ],
                })
                call_n = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "OK", "issues": []}), "v58")
                    call_n[0] += 1
                    u0 = next(x["content"] for x in b["messages"] if x.get("role") == "user")
                    if "MILESTONE ds1:" in u0:
                        if not any(x.get("role") == "tool" for x in b["messages"]):
                            return tc_msg("dreamscape", {"mode": "blueprint", "template": "MAP_LITTLEROOT_TOWN", "name": "Star Trail", "biome": "emerald_route", "width": 16, "height": 14, "seed": 7}, f"a58_{call_n[0]}")
                        obs = json.loads(next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool"))["observation"]["result"]
                        return tc_msg("stage_draft", {"title": "M1 Star Trail", "operations": obs["stage_draft_operations"]}, f"a58_{call_n[0]}")
                    return tc_msg("stage_draft", {"title": "M2 Star Trail Sign", "operations": [
                        {"op": "adventure.event_create", "params": {"id": "MAP_MAZORA_STAR_TRAIL", "label": "Mazora_StarSign", "steps": [{"kind": "message", "value": "Star Trail Ahead!"}]}},
                    ]}, f"a58_{call_n[0]}")
                rows = [{"id": "z-ai/glm-5.3:thinking", "context": 1048576, "max_output": 131072, "vision": True, "reasoning": True, "structured_output": True, "tool_calling": True, "parallel_tool_calls": True}]
                with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}), \
                     patch.dict(os.environ, {"STUDIO_CRUCIBLE_PROTOCOL": "auto", "STUDIO_NATIVE_TOOLS": "1"}), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}), \
                     patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}), \
                     patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}), \
                     patch.object(m, "syn_ready", return_value=True), \
                     patch.object(m, "au_task_guard", return_value=None), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "cortex_job_remaining", return_value=24), \
                     patch.object(m, "syn_http", side_effect=fh):
                    done = m.autopilot_run_sync(run["id"])
                assert done["status"] == "completed" and len(done["checkpoints"]) == 2, done
                assert not (root / "data/maps/MazoraStarTrail").exists(), "Live ROM was mutated!"
                st = m.autopilot_stage_final(run["id"])
                assert "data/maps/MazoraStarTrail/scripts.inc" in {c["path"] for c in st["preview"]["changes"]}
                m.autopilot_dispatch({"action": "delete", "id": run["id"]})
                return "Autopilot M1 created Dreamscape map -> M2 added event to new sandbox map -> combined stage OK (0 live edits)"
            exec_task("L58", "long", "2.8.1 Autopilot + Dreamscape 2-Milestone Sandbox Chaining", l58)

            def l60():
                for bad_id in ("../escape", "bad/id", "es_x;rm"):
                    for fn in (lambda x=bad_id: m.eyestosee_artifact_load(x), lambda x=bad_id: m.autopilot_load_run(x)):
                        try:
                            fn()
                            raise AssertionError(f"Should reject bad id {bad_id}")
                        except ValueError:
                            pass
                ad = m.autopilot_dir(); ad.mkdir(parents=True, exist_ok=True)
                ed = m.eyestosee_dir(); ed.mkdir(parents=True, exist_ok=True)
                ca = ad / "deadbeef12345678.json"; ce = ed / "es_corrupt1234.json"
                ca.write_text("{corrupt json"); ce.write_text("{corrupt json")
                try:
                    assert isinstance(m.autopilot_list_runs(), list) and isinstance(m.eyestosee_artifact_list(), list)
                finally:
                    ca.unlink(missing_ok=True); ce.unlink(missing_ok=True)
                for bad_ds in ({"biome": "lava_moon", "name": "Bad"}, {"biome": "coastal_town", "name": "123Invalid"}, {"biome": "coastal_town", "name": "TooSmall", "width": 4, "height": 4}):
                    try:
                        m.dreamscape_synthesize_map(bad_ds)
                        raise AssertionError(f"Should reject {bad_ds}")
                    except ValueError:
                        pass
                return "Path traversal, corrupt JSON resilience & invalid Dreamscape boundary fuzzing all passed"
            exec_task("L60", "long", "2.8.1 Security, Corrupt-JSON & Boundary Fuzzing (2.6–2.8)", l60)

            def l61():
                res = run_agent("Add comment to src/pokemon.c", lambda p, u, b: tc_msg("stage_draft", {
                    "title": "Flat source.patch comment",
                    "operations": [{"op": "source.patch", "params": {"path": "src/pokemon.c", "mode": "edit", "old": "return P_SHINY_ODDS;", "new_text": "// flat ok\nreturn P_SHINY_ODDS;"}}],
                }), extra_env={"STUDIO_CC": fake_cc})
                assert res["crucible_status"] == "review_ready", res
                return "Top-level old/new_text on source.patch auto-wrapped into patches:[{old_text,new_text}]"
            exec_task("L61", "long", "2.8.2 LL02 Flat source.patch Top-Level Alias Wrapper", l61)

            def l62():
                assert m._CORTEX_DEFAULTS["daily_requests"] == 5000 and m._COG_MAX_THREADS == 500
                with patch.dict(os.environ, {"STUDIO_DAILY_REQUESTS": "777"}):
                    assert m.cortex_limits()["daily_requests"] == 777
                before_n = len(list(m.cog_root().glob("*.json")))
                with patch.object(m, "evo_config", return_value={"evolved": True}):
                    st1 = m.evo_dispatch({"action": "chat_new", "profile_id": m.PROFILE_ID})
                    cid = st1.get("conversation_id") or (st1.get("conversation") or {}).get("id")
                    assert cid and len(list(m.cog_root().glob("*.json"))) == before_n + 1, st1
                    m.evo_dispatch({"action": "chat_delete", "profile_id": m.PROFILE_ID, "conversation_id": cid, "confirm": True})
                assert len(list(m.cog_root().glob("*.json"))) == before_n
                return "daily_requests=5000 + STUDIO_DAILY_REQUESTS + max_threads=500 + chat_new/chat_delete zero-leak verified"
            exec_task("L62", "long", "2.8.2 Cortex Limits, Thread Cap & Chat Cleanup Lifecycle", l62)

            def l63():
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Blueprint ID map OK.", "issues": []}), "v63")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("dreamscape", {"mode": "blueprint", "template": "MAP_LITTLEROOT_TOWN", "name": "Short Id Cove", "biome": "coastal_town", "width": 16, "height": 14, "seed": 55}, "bp1")
                    obs = json.loads(next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool"))["observation"]["result"]
                    bp_id = obs["blueprint_id"]
                    assert bp_id.startswith("ds_bp_") and obs.get("status") == "ready" and "operations" not in obs, obs
                    return tc_msg("stage_draft", {"title": "Dreamscape Short Id Cove", "blueprint_id": bp_id}, "bp2")
                res = run_agent("Create Short Id Cove using dreamscape blueprint_id.", fh)
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                assert "data/maps/MazoraShortIdCove/map.json" in res["static_verification"]["changed_files"]
                ds_led = [x for x in (res.get("crucible_working_ledger") or []) if x.get("tool") == "dreamscape"]
                assert ds_led and ds_led[0].get("status") == "ready" and ds_led[0].get("blueprint_id", "").startswith("ds_bp_"), ds_led
                return "dreamscape -> blueprint_id -> stage_draft staged in 2 calls with ledger status=ready"
            exec_task("L63", "long", "2.8.3 LL04 One-Line Dreamscape blueprint_id Staging", l63)

            def l64():
                def fake_429(prov, path, body=None):
                    raise OSError("Cloud provider HTTP 429: rate or quota limit (retry_after=15s; code=rate_limit_exceeded; Hosted search quota)")
                with patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "syn_http", side_effect=fake_429):
                    r_ws = m.web_search_read({"query": "pokeemerald"}, allow_web_search=True)
                    r_sg = m.eyestosee_generate_sprite({"prompt": "emerald crystal gecko", "preset": "battle_front", "run_vision_qa": False}, allow_sprite_gen=True, cloud=False)
                assert r_ws["status"] == "rate_limited" and "rate_limit_exceeded" in r_ws["reason"], r_ws
                assert r_sg["status"] == "rate_limited" and "rate_limit_exceeded" in r_sg["reason"], r_sg
                with m.cortex_db(True) as db:
                    assert m.cortex_hold(db, "nano") is None, "Auxiliary 429 MUST NOT poison main 'nano' provider hold!"
                    db.execute("DELETE FROM calls WHERE provider IN ('nano_web_search','nano_image_gen')")
                    db.commit()
                return "web_search + sprite_generate 429 returned structured reason & kept 'nano' chat hold clear"
            exec_task("L64", "long", "2.8.3 LL05/LL06 Aux-Tool 429 Isolation & Structured Errors", l64)

            def l65():
                err_body = json.dumps({"error": {"code": "api_key_rpd_limit", "message": "Daily limit exceeded", "retry_after": 42}}).encode("utf-8")
                hdrs = {"Retry-After": "42"}
                he = urllib.error.HTTPError("https://api.nano-gpt.com/api/v1/data/web/search", 429, "Too Many Requests", hdrs, io.BytesIO(err_body))
                class FakeOpener:
                    def open(self, req, timeout=30):
                        raise he
                with patch.object(m, "syn_credentials", return_value=("https://api.nano-gpt.com/api/v1", "sk-nano-test")), \
                     patch.object(urllib.request, "build_opener", return_value=FakeOpener()):
                    try:
                        m.syn_http("nano", "/data/web/search", {"query": "test"})
                        raise AssertionError("Expected OSError")
                    except OSError as exc:
                        msg = str(exc)
                assert "HTTP 429" in msg and "retry_after=42s" in msg and "code=api_key_rpd_limit" in msg and "Daily limit exceeded" in msg, msg
                return f"Parsed NanoGPT 429 detail: {msg[:95]}"
            exec_task("L65", "long", "2.8.3 NanoGPT HTTPError Body & Retry-After Parsing", l65)

            def l66():
                turn = [0]
                def fh(p, u, b):
                    if u == "/data/web/search":
                        raise OSError("Cloud provider HTTP 429: rate or quota limit (code=insufficient_balance; Hosted search requires balance)")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("web_search", {"query": "pokeemerald features"}, "w66")
                    tmsg = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    assert "rate_limited" in tmsg and "insufficient_balance" in tmsg, tmsg
                    return stop_msg("Web search returned rate_limited (insufficient_balance); chat remains active.", "w66_ans")
                res = run_agent("Search pokeemerald features online.", fh, perm="read", allow_web=True)
                with m.cortex_db(True) as db:
                    assert m.cortex_hold(db, "nano") is None
                    db.execute("DELETE FROM calls WHERE provider='nano_web_search'")
                    db.commit()
                assert turn[0] == 2 and res["crucible_status"] == "model_report" and "insufficient_balance" in res["answer"], res
                return "Agent received structured web_search 429 reason and finished cleanly with 0 global lockout"
            exec_task("L66", "long", "2.8.3 Agent Graceful Recovery From Aux Tool 429", l66)

            def l67():
                gen_im = Image.new("RGB", (512, 512), (255, 0, 255))
                for y in range(110, 410):
                    for x in range(130, 390):
                        gen_im.putpixel((x, y), (40, 200, 140))
                gb = io.BytesIO(); gen_im.save(gb, format="PNG")
                gb64 = base64.b64encode(gb.getvalue()).decode("ascii")
                seen_model = []
                def fake_nano(prov, path, body=None):
                    if path == "/subscription/usage":
                        return {"active": True, "state": "active", "limits": {"dailyImages": {"used": 2, "limit": 100}}}
                    if path == "/image-models?detailed=true":
                        return {"data": [
                            {"id": "paid/cheap-model", "name": "Cheap", "available": True, "capabilities": {"image_generation": True}, "supported_parameters": {"resolutions": ["1024x1024"], "fixed_image_count": 1}, "pricing": {"currency": "USD", "per_image": {"1024x1024": 0.005}}},
                            {"id": "qwen-image", "name": "Qwen Image", "available": True, "capabilities": {"image_generation": True}, "supported_parameters": {"resolutions": ["1024x1024"], "fixed_image_count": 1}, "pricing": {"currency": "USD", "per_image": {"1024x1024": 0.02}}},
                        ]}
                    if path == "/images/generations":
                        seen_model.append(body.get("model"))
                        return {"data": [{"b64_json": gb64}], "usage": {"cost": 0, "currency": "USD"}}
                    return {}
                (m.canvas_root() / "catalog.json").unlink(missing_ok=True)
                m.eyestosee_generate_sprite._sub_cache = None
                with patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "revision": 1}), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "syn_http", side_effect=fake_nano):
                    out = m.eyestosee_generate_sprite({"prompt": "emerald gecko starter", "preset": "battle_front", "run_vision_qa": False}, allow_sprite_gen=True, cloud=False)
                m.eyestosee_artifacts_dispatch({"action": "delete", "id": out["artifact_id"]})
                assert seen_model == ["qwen-image"] and out["model"] == "qwen-image" and out["cost_usd"] == 0.0 and out["compliance"]["valid_4bpp"], (seen_model, out)
                return "Active Pro subscription auto-routed sprite_generate to $0 qwen-image (4bpp OK)"
            exec_task("L67", "long", "2.8.4 Pro Subscription-Included Image Model Routing ($0)", l67)

            def l68():
                gen_im = Image.new("RGB", (512, 512), (255, 0, 255))
                for y in range(120, 400):
                    for x in range(120, 400):
                        gen_im.putpixel((x, y), (70, 160, 240))
                gb = io.BytesIO(); gen_im.save(gb, format="PNG")
                gb64 = base64.b64encode(gb.getvalue()).decode("ascii")
                tried = []
                def fake_nano(prov, path, body=None):
                    if path == "/subscription/usage":
                        return {"available": False}
                    if path == "/image-models?detailed=true":
                        return {"data": [
                            {"id": "paid/usd-only", "name": "PaidOnly", "available": True, "capabilities": {"image_generation": True}, "supported_parameters": {"resolutions": ["1024x1024"], "fixed_image_count": 1}, "pricing": {"currency": "USD", "per_image": {"1024x1024": 0.005}}},
                            {"id": "qwen-image", "name": "Qwen Image", "available": True, "capabilities": {"image_generation": True}, "supported_parameters": {"resolutions": ["1024x1024"], "fixed_image_count": 1}, "pricing": {"currency": "USD", "per_image": {"1024x1024": 0.02}}},
                        ]}
                    if path == "/images/generations":
                        tried.append(body.get("model"))
                        if body.get("model") == "paid/usd-only":
                            raise OSError("Cloud provider HTTP 429: rate or quota limit (code=api_key_usd_limit; USD cap reached)")
                        return {"data": [{"b64_json": gb64}], "usage": {"cost": 0, "currency": "USD"}}
                    return {}
                (m.canvas_root() / "catalog.json").unlink(missing_ok=True)
                m.eyestosee_generate_sprite._sub_cache = None
                with patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "revision": 1}), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "syn_http", side_effect=fake_nano):
                    out = m.eyestosee_generate_sprite({"prompt": "crystal gecko", "preset": "battle_front", "run_vision_qa": False}, allow_sprite_gen=True, cloud=False)
                m.eyestosee_artifacts_dispatch({"action": "delete", "id": out["artifact_id"]})
                assert tried == ["paid/usd-only", "qwen-image"] and out["model"] == "qwen-image" and out["compliance"]["valid_4bpp"], (tried, out)
                return "api_key_usd_limit cleanly fell back from paid/usd-only -> $0 qwen-image"
            exec_task("L68", "long", "2.8.4 LL06 api_key_usd_limit -> Subscription Image Fallback", l68)

            def l69():
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Auto-mode map OK.", "issues": []}), "v69")
                    turn[0] += 1
                    if turn[0] in (1, 2):
                        return tc_msg("dreamscape", {"template": "MAP_LITTLEROOT_TOWN", "name": "Auto Mode Bay", "biome": "coastal_town", "width": 16, "height": 14}, f"am{turn[0]}")
                    tmsg = json.loads(next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool"))["observation"]["result"]
                    assert tmsg.get("already_inspected") is True and tmsg.get("blueprint_id", "").startswith("ds_bp_"), tmsg
                    return tc_msg("stage_draft", {"title": "Dreamscape Auto Mode Bay", "blueprint_id": tmsg["blueprint_id"]}, "am3")
                res = run_agent("Create Auto Mode Bay with dreamscape.", fh)
                assert turn[0] == 3 and res["crucible_status"] == "review_ready", res
                assert "data/maps/MazoraAutoModeBay/map.json" in res["static_verification"]["changed_files"]
                return "Omitted mode auto-inferred blueprint + duplicate-read hint surfaced blueprint_id -> review_ready"
            exec_task("L69", "long", "2.8.4 LL04 Dreamscape Auto-Mode & Duplicate blueprint_id Hint", l69)

            def l70():
                srv70 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
                threading.Thread(target=srv70.serve_forever, daemon=True).start()
                u70 = f"http://127.0.0.1:{srv70.server_port}"
                def post70(path, payload):
                    req = urllib.request.Request(u70 + path, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                    try:
                        with urllib.request.urlopen(req, timeout=15) as r:
                            return r.status, json.loads(r.read().decode("utf-8"))
                    except urllib.error.HTTPError as he:
                        return he.code, json.loads(he.read().decode("utf-8"))
                rows = [{"id": "z-ai/glm-5.3:thinking", "context": 1048576, "max_output": 131072, "vision": True, "reasoning": True, "structured_output": True, "tool_calling": True, "parallel_tool_calls": True}]
                ap_id = None
                try:
                    with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}), \
                         patch.dict(os.environ, {"STUDIO_CRUCIBLE_PROTOCOL": "auto", "STUDIO_NATIVE_TOOLS": "1"}), \
                         patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}), \
                         patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}), \
                         patch.object(m, "evo_config", return_value={"evolved": True}), \
                         patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}), \
                         patch.object(m, "syn_ready", return_value=True), \
                         patch.object(m, "au_task_guard", return_value=None), \
                         patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                         patch.object(m, "cortex_job_remaining", return_value=24), \
                         patch.object(m, "syn_http", side_effect=lambda p, u, b: tc_msg("stage_draft", {"title": "Async Buff", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 72}}}]}, "a70")):
                        c_s, b_s = post70("/autopilot", {"action": "start", "confirm": True, "profile_id": m.PROFILE_ID, "goal": "Async buff Eevee", "max_usd": 0.50, "milestones": [{"id": "m1", "title": "Buff Eevee", "description": "Raise Eevee speed", "depends": []}]})
                        assert c_s == 200 and b_s.get("ok"), (c_s, b_s)
                        ap_id = b_s["run"]["id"]
                        run_obj = b_s["run"]
                        for _ in range(60):
                            time.sleep(0.1)
                            cg, g_r = post70("/autopilot", {"action": "get", "id": ap_id, "profile_id": m.PROFILE_ID})
                            assert cg == 200, (cg, g_r)
                            run_obj = g_r["run"]
                            if not g_r.get("active") and run_obj.get("status") not in ("running", "pending"):
                                break
                        assert run_obj["status"] == "completed", run_obj
                        csf, sf = post70("/autopilot", {"action": "stage_final", "id": ap_id, "profile_id": m.PROFILE_ID})
                        assert csf == 200 and sf["ok"] and len(sf["preview"]["changes"]) == 1, (csf, sf)
                        cdel, bdel = post70("/autopilot", {"action": "delete", "id": ap_id, "profile_id": m.PROFILE_ID})
                        assert cdel == 200 and bdel.get("ok"), (cdel, bdel)
                        ap_id = None
                finally:
                    if ap_id:
                        try: m.autopilot_dispatch({"action": "delete", "id": ap_id})
                        except Exception: pass
                    srv70.shutdown(); srv70.server_close()
                return "Async HTTP /autopilot start -> poll get (host_root pinned) -> stage_final -> delete verified"
            exec_task("L70", "long", "2.8.4 LL07 Async HTTP /autopilot Start + Poll Lifecycle", l70)

            def l71():
                r_bio = m.dreamscape_read({"mode": "biomes", "template": "MAP_LITTLEROOT_TOWN", "biome": "coastal_town"})
                assert r_bio.get("mode") == "biomes" and len(r_bio.get("biomes") or []) == 5, r_bio
                cr_mod = sys.modules["crucible_reads"]
                _, norm_bio = cr_mod.normalize(m, "dreamscape", {"mode": "biomes", "template": "MAP_LITTLEROOT_TOWN"})
                assert norm_bio["mode"] == "biomes", norm_bio
                return "mode=biomes preserved even when template/biome passed without name"
            exec_task("L71", "long", "2.8.5 LL04 Dreamscape Biomes Mode Guard (No False Hijack)", l71)

            def l72():
                bp1 = m.dreamscape_synthesize_map({"template": "MAP_LITTLEROOT_TOWN", "name": "MAP_MAZORA_TORTURE_COVE", "biome": "coastal_town", "width": 16, "height": 14})
                assert bp1["name"] == "Torture Cove" and bp1["id"] == "MAP_MAZORA_TORTURE_COVE", bp1
                bp2 = m.dreamscape_synthesize_map({"template": "MAP_LITTLEROOT_TOWN", "map_name": "crystal-lagoon_bay", "biome": "coastal_town", "width": 16, "height": 14})
                assert bp2["name"] == "crystal lagoon bay" and bp2["id"] == "MAP_MAZORA_CRYSTAL_LAGOON_BAY", bp2
                cr_mod = sys.modules["crucible_reads"]
                _, norm_al = cr_mod.normalize(m, "dreamscape", {"map_name": "Coral_Bay", "biome": "coastal_town"})
                assert norm_al["mode"] == "blueprint" and norm_al["name"] == "Coral_Bay", norm_al
                return "Sanitized MAP_MAZORA_TORTURE_COVE, crystal-lagoon_bay & map_name alias cleanly"
            exec_task("L72", "long", "2.8.5 LL04 Dreamscape Name Sanitizer & Alias Normalization", l72)

            def l73():
                srv73 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
                threading.Thread(target=srv73.serve_forever, daemon=True).start()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{srv73.server_port}/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("ms27GalleryGrid", "ms27GalleryRefresh", "refreshGallery", "Saved 4bpp sprites"):
                        assert tok in html, f"Missing EyestoSee Gallery token {tok}"
                    jm = re.search(r'<script id="ms27Boot">(.*?)</script>', html, re.S)
                    assert jm and js_check_delimiters(jm.group(1)), "Unbalanced JS ms27Boot after Gallery tab"
                finally:
                    srv73.shutdown(); srv73.server_close()
                ent = sys.modules["crucible_runtime"].summarize_observation("E1", "dreamscape", {"error": "bad"}, {"mode": "blueprint", "name": "Test Cove", "biome": "coastal_town"})
                assert ent.get("args", {}).get("name") == "Test Cove" and ent["args"].get("mode") == "blueprint", ent
                return "EyestoSee Gallery tab JS balanced + dreamscape ledger args captured"
            exec_task("L73", "long", "2.8.5 EyestoSee UI Gallery Tab & Dreamscape Ledger Args", l73)

            def l74():
                ol_bin = root / "data/layouts/OldaleTown/map.bin"
                orig_ol = ol_bin.read_bytes()
                try:
                    bad_cells = list(struct.unpack("<64H", orig_ol))
                    bad_cells[10] = 0x05D4
                    ol_bin.write_bytes(struct.pack("<64H", *bad_cells))
                    st = m.dreamscape_dispatch({
                        "action": "stage", "confirm": True, "template": "MAP_LITTLEROOT_TOWN",
                        "name": "Clean Plaza", "biome": "coastal_town", "width": 16, "height": 14, "seed": 77,
                    })
                    warn_txt = st["preview"].get("warning", "")
                    assert "LAYOUT_OLDALE_TOWN" not in warn_txt, f"Untouched layout leaked into Object Safety warning: {warn_txt}"
                finally:
                    ol_bin.write_bytes(orig_ol)
                srv74 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
                threading.Thread(target=srv74.serve_forever, daemon=True).start()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{srv74.server_port}/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("ms29Style", "ms29Boot", "scrubStrayMsg", "syncCommandHighlights", "ms29-active", "ms29FakemonPane", "front2file"):
                        assert tok in html, f"Missing 2.9 UI token {tok}"
                    sm = re.search(r'<style id="ms29Style">(.*?)</style>', html, re.S)
                    assert sm and re.sub(r"/\*.*?\*/", "", sm.group(1), flags=re.S).count("{") == re.sub(r"/\*.*?\*/", "", sm.group(1), flags=re.S).count("}"), "Unbalanced ms29Style"
                    jm = re.search(r'<script id="ms29Boot">(.*?)</script>', html, re.S)
                    assert jm and js_check_delimiters(jm.group(1)), "Unbalanced JS ms29Boot"
                finally:
                    srv74.shutdown(); srv74.server_close()
                return "smart_raw_guard scoped to changed layouts + #msg scrub + active highlights + ms29Boot balanced"
            exec_task("L74", "long", "2.9 Screenshot Fixes (Safety Scope, #msg Scrub, Active Highlights)", l74)

            def l75():
                f_im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
                for y in range(18, 58):
                    for x in range(18, 46):
                        f_im.putpixel((x, y), (40, 210, 170, 255) if y < 38 else (30, 120, 90, 255))
                for style_a in ("bob", "glow", "bounce"):
                    f2 = m.eyestosee_make_anim_frame2(f_im, style=style_a)
                    assert f2.size == (64, 64) and f2.tobytes() != f_im.tobytes(), f"Frame 2 {style_a} was identical"
                pal = [(255, 0, 255), (40, 208, 168), (24, 120, 88), (24, 24, 24)] + [(0, 0, 0)] * 12
                sh = m.eyestosee_make_shiny_palette(pal, hue_shift="auto")
                assert len(sh) == 16 and sh[0] == (255, 0, 255) and sh[1] != pal[1] and sh[3] == pal[3], sh[:5]
                fb = io.BytesIO(); f_im.save(fb, format="PNG")
                fb64 = base64.b64encode(fb.getvalue()).decode("ascii")
                seed_id = "es_seedref12345"
                ed = m.eyestosee_dir(); ed.mkdir(parents=True, exist_ok=True)
                (ed / f"{seed_id}.json").write_text(json.dumps({"id": seed_id, "profile_id": m.PROFILE_ID, "preset": "battle_front"}))
                (ed / f"{seed_id}_raw.png").write_bytes(fb.getvalue())
                saw_ref = [False]
                def fake_img(prov, path, body=None):
                    if path == "/images/generations":
                        if "imageDataUrl" in (body or {}):
                            saw_ref[0] = True
                        return {"data": [{"b64_json": fb64}], "usage": {"cost": 0, "currency": "USD"}}
                    return {}
                try:
                    with patch.object(m, "evo_config", return_value={"evolved": True}), \
                         patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                         patch.object(m, "syn_http", side_effect=fake_img):
                        res = m.eyestosee_generate_sprite({"prompt": "back view of crystal gecko", "preset": "battle_back", "reference_artifact_id": seed_id, "model": "qwen-image", "run_vision_qa": False}, allow_sprite_gen=True, cloud=False)
                    assert saw_ref[0] and res["mode"] == "edit" and res["reference"] == f"artifact:{seed_id}", (saw_ref, res)
                    m.eyestosee_artifacts_dispatch({"action": "delete", "id": res["artifact_id"]})
                finally:
                    m.eyestosee_artifacts_dispatch({"action": "delete", "id": seed_id})
                return "reference_artifact_id img2img chaining + bob/glow/bounce Frame 2 + RGB555 shiny.pal verified"
            exec_task("L75", "long", "2.9 Artifact Chaining, $0 Frame 2 Animator & Auto-Shiny Palette", l75)

            def l76():
                f_im = Image.new("RGB", (128, 128), (255, 0, 255))
                for y in range(24, 110):
                    for x in range(28, 100):
                        f_im.putpixel((x, y), (45, 220, 175) if (x + y) % 5 else (110, 240, 255))
                fb = io.BytesIO(); f_im.save(fb, format="PNG")
                pkg = m.eyestosee_build_fakemon_package({"name": "Crystile", "front_png_b64": base64.b64encode(fb.getvalue()).decode("ascii"), "auto_anim": "glow", "shiny_hue_shift": "auto"})
                try:
                    assert pkg["package_id"].startswith("fk_") and pkg["frames_distinct"] is True and pkg["compliance"]["valid_4bpp"] and pkg["compliance"]["shared_palette"], pkg["compliance"]
                    af = Image.open(io.BytesIO(base64.b64decode(pkg["anim_front_b64"])))
                    bk = Image.open(io.BytesIO(base64.b64decode(pkg["back_b64"])))
                    ic = Image.open(io.BytesIO(base64.b64decode(pkg["icon_b64"])))
                    assert af.size == (64, 128) and bk.size == (64, 64) and ic.size == (32, 64), (af.size, bk.size, ic.size)
                    assert af.getpalette()[:48] == bk.getpalette()[:48], "anim_front and back MUST share exact 16-color palette!"
                    assert pkg["jasc_pal"] != pkg["shiny_pal"] and pkg["shiny_pal"].startswith("JASC-PAL\n0100\n16\n")
                finally:
                    m.eyestosee_artifacts_dispatch({"action": "delete", "id": pkg["package_id"]})
                return f"Unified {pkg['package_id']} (64x128 2-frame + 64x64 back + 32x64 icon + shared normal/shiny.pal)"
            exec_task("L76", "long", "2.9 Fakemon Package Assembler & Joint 15-Color Palette", l76)

            def l77():
                ef_p = root / "graphics/pokemon/eevee/front.png"
                orig_ef = ef_p.read_bytes()
                im128 = Image.new("P", (64, 128), 1)
                im128.putpalette([255, 0, 255] + [180, 120, 60] * 15 + [0] * (768 - 48))
                im128.save(ef_p)
                f_im = Image.new("RGB", (128, 128), (255, 0, 255))
                for y in range(20, 108):
                    for x in range(24, 104):
                        f_im.putpixel((x, y), (35, 205, 160))
                fb = io.BytesIO(); f_im.save(fb, format="PNG")
                seed_id = "es_gecko999999"
                ed = m.eyestosee_dir(); ed.mkdir(parents=True, exist_ok=True)
                (ed / f"{seed_id}.json").write_text(json.dumps({"id": seed_id, "profile_id": m.PROFILE_ID, "preset": "battle_front"}))
                (ed / f"{seed_id}_raw.png").write_bytes(fb.getvalue())
                created_pkg = [None]
                turn = [0]
                try:
                    def fh(p, u, b):
                        um = b["messages"][-1]["content"]
                        if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                            return stop_msg(json.dumps({"verdict": "pass", "summary": "Fakemon sprite staged cleanly.", "issues": []}), "v77")
                        turn[0] += 1
                        if turn[0] == 1:
                            return tc_msg("fakemon_forge", {"name": "Crystile", "front_artifact_id": seed_id, "auto_anim": "bounce"}, "fk1")
                        obs = json.loads(next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool"))["observation"]["result"]
                        created_pkg[0] = obs["package_id"]
                        return tc_msg("stage_draft", {"title": "Install Crystile sprites onto Eevee", "operations": [
                            {"op": "creature.sprites_stage", "params": {"id": "SPECIES_EEVEE", "package_id": obs["package_id"]}},
                        ]}, "fk2")
                    res = run_agent("Assemble a Fakemon package from es_gecko999999 and stage it onto Eevee.", fh)
                    assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                    ch = set(res["static_verification"]["changed_files"])
                    assert {"graphics/pokemon/eevee/front.png", "graphics/pokemon/eevee/back.png", "graphics/pokemon/eevee/normal.pal", "graphics/pokemon/eevee/shiny.pal"} <= ch, ch
                finally:
                    ef_p.write_bytes(orig_ef)
                    m.eyestosee_artifacts_dispatch({"action": "delete", "id": seed_id})
                    if created_pkg[0]:
                        m.eyestosee_artifacts_dispatch({"action": "delete", "id": created_pkg[0]})
                return "Porygon-Z fakemon_forge -> stage_draft(creature.sprites_stage) staged 64x128 anim + back + normal/shiny.pal (0 live edits)"
            exec_task("L77", "long", "2.9 Porygon-Z fakemon_forge -> creature.sprites_stage Loop", l77)

            def l78():
                ops = m.OPERATION_REGISTRY
                assert ops["mechanics.species_create"]["crucible"]["agent_policy"] == "typed_candidate", ops["mechanics.species_create"]["crucible"]
                assert ops["creature.sprites_stage"]["crucible"]["agent_policy"] == "typed_candidate", ops["creature.sprites_stage"]["crucible"]
                cc_mod = sys.modules["crucible_contracts"]
                gen = set()
                r1 = cc_mod.resolve_native(m, {"op": "mechanics.species_create", "params": {"name": "Crystile", "identifier": "CRYSTILE"}}, ops, set(), lambda x: None, gen)
                assert r1["params"]["confirm"] is True
                gen.add(("species_create", "SPECIES_CRYSTILE"))
                r2 = cc_mod.resolve_native(m, {"op": "species.update", "params": {"id": "SPECIES_CRYSTILE", "values": {"baseSpeed": 85}}}, ops, set(), lambda x: None, gen)
                r3 = cc_mod.resolve_native(m, {"op": "creature.sprites_stage", "params": {"id": "SPECIES_CRYSTILE", "package_id": "fk_1234567890ab"}}, ops, set(), lambda x: None, gen)
                assert r2["params"]["id"] == "SPECIES_CRYSTILE" and r3["params"]["id"] == "SPECIES_CRYSTILE" and r3["params"]["confirm"] is True
                return "mechanics.species_create + species.update + creature.sprites_stage atomic draft chaining verified"
            exec_task("L78", "long", "2.9 Atomic Fakemon Draft Chaining (Create + Stats + Sprites)", l78)

            def l79():
                srv79 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
                threading.Thread(target=srv79.serve_forever, daemon=True).start()
                u79 = f"http://127.0.0.1:{srv79.server_port}"
                def post79(path, payload):
                    req = urllib.request.Request(u79 + path, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                    try:
                        with urllib.request.urlopen(req, timeout=15) as r:
                            return r.status, json.loads(r.read().decode("utf-8"))
                    except urllib.error.HTTPError as he:
                        return he.code, json.loads(he.read().decode("utf-8"))
                f_im = Image.new("RGB", (96, 96), (255, 0, 255))
                for y in range(18, 78):
                    for x in range(20, 76):
                        f_im.putpixel((x, y), (50, 215, 165))
                fb = io.BytesIO(); f_im.save(fb, format="PNG")
                pkg_id = None
                try:
                    c1, b1 = post79("/eyestosee/fakemon-forge", {"name": "HttpGecko", "front_png_b64": base64.b64encode(fb.getvalue()).decode("ascii"), "auto_anim": "bob"})
                    assert c1 == 200 and b1.get("package_id", "").startswith("fk_"), (c1, b1)
                    pkg_id = b1["package_id"]
                    c_no, _ = post79("/eyestosee/stage-sprites", {"id": "SPECIES_EEVEE", "package_id": pkg_id})
                    c_ok, b_ok = post79("/eyestosee/stage-sprites", {"confirm": True, "id": "SPECIES_EEVEE", "package_id": pkg_id})
                    assert c_no == 400 and c_ok == 200 and b_ok.get("ok") and len(b_ok["preview"]["changes"]) >= 3, (c_no, c_ok, b_ok)
                finally:
                    if pkg_id:
                        m.eyestosee_artifacts_dispatch({"action": "delete", "id": pkg_id})
                    srv79.shutdown(); srv79.server_close()
                return "HTTP /eyestosee/fakemon-forge (200) + /eyestosee/stage-sprites (400 unconfirmed / 200 staged) verified"
            exec_task("L79", "long", "2.9 Live HTTP /eyestosee/fakemon-forge & /stage-sprites", l79)

            def l80():
                srv80 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
                threading.Thread(target=srv80.serve_forever, daemon=True).start()
                u80 = f"http://127.0.0.1:{srv80.server_port}"
                def post80(path, payload):
                    req = urllib.request.Request(u80 + path, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                    with urllib.request.urlopen(req, timeout=15) as r:
                        return r.status, json.loads(r.read().decode("utf-8"))
                try:
                    with urllib.request.urlopen(u80 + "/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("window.ms29LoadStagedPreview", "Building / Structure (80×64)", "Place on Map", "/eyestosee/stage-building"):
                        assert tok in html, f"Missing 2.9.1 bridge token {tok}"
                    for jid in ("ms26Boot", "ms27Boot", "ms28Boot", "ms29Boot"):
                        jm = re.search(rf'<script id="{jid}">(.*?)</script>', html, re.S)
                        assert jm and js_check_delimiters(jm.group(1)), f"Unbalanced JS {jid}"
                    c_ds, b_ds = post80("/dreamscape", {"action": "stage", "confirm": True, "template": "MAP_LITTLEROOT_TOWN", "name": "Bridge Bay", "biome": "coastal_town", "width": 16, "height": 14, "seed": 31})
                    assert c_ds == 200 and isinstance(b_ds.get("command_document"), dict) and b_ds["preview"].get("token"), b_ds
                finally:
                    srv80.shutdown(); srv80.server_close()
                return "window.ms29LoadStagedPreview wired to EyestoSee/Dreamscape/Autopilot + command_document verified"
            exec_task("L80", "long", "2.9.1 1-Click Command Studio Staging Bridge & UI Delimiters", l80)

            def l81():
                b_im = Image.new("RGB", (256, 256), (255, 0, 255))
                for y in range(40, 220):
                    for x in range(28, 228):
                        b_im.putpixel((x, y), (235, 228, 210) if y > 105 else (195, 92, 65))
                bb = io.BytesIO(); b_im.save(bb, format="PNG")
                bb64 = base64.b64encode(bb.getvalue()).decode("ascii")
                pr = m.eyestosee_process_sprite({"png_b64": bb64, "preset": "building", "remove_bg": True})
                assert pr["compliance"]["valid_4bpp"] and pr["compliance"]["width"] == 80 and pr["compliance"]["height"] == 64, pr["compliance"]
                created_art = [None]
                turn = [0]
                try:
                    def fh(p, u, b):
                        if u == "/data/web/search":
                            return {"provider": "linkup", "depth": "standard", "cost": 0.006, "data": [{"name": "Doric Temple", "url": "https://example.org/doric", "content": "White marble columns, triangular pediment, terracotta tile roof."}]}
                        if u == "/images/generations":
                            return {"data": [{"b64_json": bb64}], "usage": {"cost": 0, "currency": "USD"}}
                        um = b["messages"][-1]["content"]
                        if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                            return stop_msg(json.dumps({"verdict": "pass", "summary": "Greek temple looks crisp on map.", "issues": []}), "v81")
                        turn[0] += 1
                        if turn[0] == 1:
                            return tc_msg("web_search", {"query": "ancient Greek Doric temple pixel art colors"}, "gb1")
                        if turn[0] == 2:
                            return tc_msg("sprite_generate", {"prompt": "Ancient Greek marble temple with Doric columns and terracotta roof", "preset": "building", "model": "qwen-image"}, "gb2")
                        obs = json.loads(next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool"))["observation"]["result"]
                        created_art[0] = obs["artifact_id"]
                        return tc_msg("stage_draft", {"title": "Place Greek Temple in Oldale", "operations": [
                            {"op": "map.artwork_stage", "params": {"id": "MAP_OLDALE_TOWN", "name": "GreekTemple", "artifact_id": obs["artifact_id"], "x": 1, "y": 3}},
                        ]}, "gb3")
                    res = run_agent("Research Greek Doric temples online, generate a custom building sprite, and place it onto Oldale Town at (1,3).", fh, allow_web=True, allow_sprite=True)
                    assert turn[0] == 3 and res["crucible_status"] == "review_ready", res
                    ch = set(res["static_verification"]["changed_files"])
                    assert "data/tilesets/secondary/mazora_greektemple/tiles.png" in ch and "data/layouts/OldaleTown/map.bin" in ch, ch
                finally:
                    if created_art[0]:
                        m.eyestosee_artifacts_dispatch({"action": "delete", "id": created_art[0]})
                return "web_search -> sprite_generate(preset=building 80x64) -> stage_draft(map.artwork_stage) -> review_ready (0 live edits)"
            exec_task("L81", "long", "2.9.1 Research -> Custom Building Forge -> Map Tileset Staging", l81)

            def l82():
                srv82 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
                threading.Thread(target=srv82.serve_forever, daemon=True).start()
                u82 = f"http://127.0.0.1:{srv82.server_port}"
                def post82(path, payload):
                    req = urllib.request.Request(u82 + path, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                    try:
                        with urllib.request.urlopen(req, timeout=15) as r:
                            return r.status, json.loads(r.read().decode("utf-8"))
                    except urllib.error.HTTPError as he:
                        return he.code, json.loads(he.read().decode("utf-8"))
                b_im = Image.new("RGBA", (80, 64), (0, 0, 0, 0))
                for y in range(4, 62):
                    for x in range(4, 76):
                        b_im.putpixel((x, y), (240, 232, 216, 255) if y > 24 else (180, 75, 55, 255))
                bb = io.BytesIO(); b_im.save(bb, format="PNG")
                b64 = base64.b64encode(bb.getvalue()).decode("ascii")
                try:
                    c_no, _ = post82("/eyestosee/stage-building", {"id": "MAP_OLDALE_TOWN", "name": "MarbleHall", "png": b64, "x": 1, "y": 3})
                    c_ok, b_ok = post82("/eyestosee/stage-building", {"confirm": True, "id": "MAP_OLDALE_TOWN", "name": "MarbleHall", "png": b64, "x": 1, "y": 3})
                    assert c_no == 400 and c_ok == 200 and b_ok.get("ok") and isinstance(b_ok.get("command_document"), dict), (c_no, c_ok, b_ok)
                    ch_paths = {c["path"] for c in b_ok["preview"]["changes"]}
                    assert "data/tilesets/secondary/mazora_marblehall/tiles.png" in ch_paths and "data/layouts/OldaleTown/map.bin" in ch_paths, ch_paths
                finally:
                    srv82.shutdown(); srv82.server_close()
                return "HTTP /eyestosee/stage-building (400 unconfirmed / 200 isolated secondary tileset + command_document)"
            exec_task("L82", "long", "2.9.1 Live HTTP /eyestosee/stage-building & Tileset Isolation", l82)

            def l83():
                b_im = Image.new("RGB", (192, 192), (255, 0, 255))
                for y in range(28, 164):
                    for x in range(24, 168):
                        b_im.putpixel((x, y), (235, 226, 205) if y > 82 else (188, 86, 60))
                bb = io.BytesIO(); b_im.save(bb, format="PNG")
                bb64 = base64.b64encode(bb.getvalue()).decode("ascii")
                forged_id = [None]
                run = m.autopilot_create_run({
                    "confirm": True, "goal": "Chapter 1 Greek Village: forge temple then place it", "max_usd": 1.0,
                    "allow_web_search": True, "allow_sprite_gen": True,
                    "milestones": [
                        {"id": "m1", "title": "Research & Forge Greek Temple + Place on Oldale", "description": "Search Greek temple refs, generate building sprite, and place on MAP_OLDALE_TOWN at (1,3)", "depends": []},
                        {"id": "m2", "title": "Add Village Head Dialogue", "description": "Add Mazora_VillageHead event to MAP_OLDALE_TOWN", "depends": ["m1"]},
                    ],
                })
                assert run["config"]["allow_web_search"] is True and run["config"]["allow_sprite_gen"] is True, run["config"]
                m1_step = [0]
                def fh(p, u, b):
                    if u == "/data/web/search":
                        return {"provider": "linkup", "depth": "standard", "cost": 0.006, "data": [{"name": "Aegean Temple", "url": "https://example.org/aegean", "content": "Whitewashed marble columns & blue/terracotta accents."}]}
                    if u == "/images/generations":
                        return {"data": [{"b64_json": bb64}], "usage": {"cost": 0, "currency": "USD"}}
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Temple looks great.", "issues": []}), "v83")
                    u0 = next(x["content"] for x in b["messages"] if x.get("role") == "user")
                    assert "Amazera Region Lore" in u0 and "Authorized creative tools:" in u0, u0[:400]
                    if "MILESTONE m1:" in u0:
                        m1_step[0] += 1
                        if m1_step[0] == 1:
                            return tc_msg("web_search", {"query": "ancient Greek Doric temple"}, "c83_1")
                        if m1_step[0] == 2:
                            return tc_msg("sprite_generate", {"prompt": "Greek marble temple", "preset": "building", "model": "qwen-image"}, "c83_2")
                        obs = json.loads(next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool"))["observation"]["result"]
                        forged_id[0] = obs["artifact_id"]
                        return tc_msg("stage_draft", {"title": "Place Greek Temple", "operations": [
                            {"op": "map.artwork_stage", "params": {"id": "MAP_OLDALE_TOWN", "name": "AegeanHall", "artifact_id": obs["artifact_id"], "x": 1, "y": 3}},
                        ]}, "c83_3")
                    return tc_msg("stage_draft", {"title": "Add Village Head script", "operations": [
                        {"op": "adventure.event_create", "params": {"id": "MAP_OLDALE_TOWN", "label": "Mazora_VillageHead", "steps": [{"kind": "message", "value": "Our ancient artifact was stolen!"}]}},
                    ]}, "c83_4")
                rows = [{"id": "z-ai/glm-5.3:thinking", "context": 1048576, "max_output": 131072, "vision": True, "reasoning": True, "structured_output": True, "tool_calling": True, "parallel_tool_calls": True}]
                try:
                    with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}),                          patch.dict(os.environ, {"STUDIO_CRUCIBLE_PROTOCOL": "auto", "STUDIO_NATIVE_TOOLS": "1"}),                          patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}),                          patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}),                          patch.object(m, "evo_config", return_value={"evolved": True}),                          patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}),                          patch.object(m, "syn_ready", return_value=True),                          patch.object(m, "au_task_guard", return_value=None),                          patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}),                          patch.object(m, "cortex_job_remaining", return_value=24),                          patch.object(m, "syn_http", side_effect=fh):
                        done = m.autopilot_run_sync(run["id"])
                    assert done["status"] == "completed" and forged_id[0], done
                    assert m.eyestosee_artifact_load(forged_id[0]).get("preview_png")
                    sf = m.autopilot_stage_final(run["id"])
                    ch_paths = {c["path"] for c in sf["preview"]["changes"]}
                    assert "data/tilesets/secondary/mazora_aegeanhall/tiles.png" in ch_paths and "data/maps/OldaleTown/scripts.inc" in ch_paths, ch_paths
                finally:
                    m.autopilot_dispatch({"action": "delete", "id": run["id"]})
                    if forged_id[0]:
                        m.eyestosee_artifacts_dispatch({"action": "delete", "id": forged_id[0]})
                return "Autopilot web_search + sprite_generate + host artifact persistence + stage_final verified"
            exec_task("L83", "long", "3.0 Autopilot Research/Forge Grants & Host Artifact Persistence", l83)

            def l84():
                b1 = Image.new("RGBA", (32, 32), (240, 232, 215, 255))
                b2 = Image.new("RGBA", (32, 32), (60, 120, 210, 255))
                buf1, buf2 = io.BytesIO(), io.BytesIO()
                b1.save(buf1, format="PNG"); b2.save(buf2, format="PNG")
                p1 = base64.b64encode(buf1.getvalue()).decode("ascii")
                p2 = base64.b64encode(buf2.getvalue()).decode("ascii")
                doc = {
                    "format": "mazora-command", "version": 1, "profile_id": m.PROFILE_ID,
                    "title": "Place 2 Greek Buildings on OldaleTown",
                    "operations": [
                        {"op": "map.artwork_stage", "payload": {"id": "MAP_OLDALE_TOWN", "name": "GreeceTown", "png": p1, "x": 0, "y": 4, "width_px": 32, "height_px": 32, "confirm": True}},
                        {"op": "map.artwork_stage", "payload": {"id": "MAP_OLDALE_TOWN", "name": "SecondTemple", "png": p2, "x": 4, "y": 4, "width_px": 32, "height_px": 32, "confirm": True}},
                    ],
                }
                prev = m.command_preview({"text": json.dumps(doc), "attachments": [], "advanced": False})
                ch = {c["path"] for c in prev["changes"]}
                assert "data/tilesets/secondary/mazora_greecetown/tiles.png" in ch, ch
                assert not any("mazora_secondtemple" in x for x in ch), f"2nd building should reuse mazora_greecetown in-place, got {ch}"
                return "2 custom buildings stacked cleanly into 1 isolated secondary tileset (no duplicate headers)"
            exec_task("L84", "long", "3.0 Multi-Building Stacking on Single Isolated Secondary Tileset", l84)

            def l85():
                ow = Image.new("RGBA", (16, 32), (0, 0, 0, 0))
                for y in range(4, 30):
                    for x in range(3, 13):
                        ow.putpixel((x, y), (45, 95, 185, 255) if y > 14 else (225, 205, 185, 255))
                ob = io.BytesIO(); ow.save(ob, format="PNG")
                ob64 = base64.b64encode(ob.getvalue()).decode("ascii")
                created_art = [None]
                turn = [0]
                try:
                    def fh(p, u, b):
                        if u == "/images/generations":
                            return {"data": [{"b64_json": ob64}], "usage": {"cost": 0, "currency": "USD"}}
                        um = b["messages"][-1]["content"]
                        if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                            return stop_msg(json.dumps({"verdict": "pass", "summary": "Greek NPC sprite looks crisp.", "issues": []}), "v85")
                        turn[0] += 1
                        if turn[0] == 1:
                            return tc_msg("sprite_generate", {"prompt": "Ancient Greek tunic villager NPC", "preset": "overworld_16x32", "model": "qwen-image"}, "ow1")
                        obs = json.loads(next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool"))["observation"]["result"]
                        created_art[0] = obs["artifact_id"]
                        return tc_msg("stage_draft", {"title": "Reskin Boy2 into Greek Villager", "operations": [
                            {"op": "field.sprite_stage", "params": {"id": "OBJ_EVENT_GFX_BOY_2", "artifact_id": obs["artifact_id"]}},
                        ]}, "ow2")
                    res = run_agent("Forge a Greek villager overworld sprite and reskin OBJ_EVENT_GFX_BOY_2.", fh, allow_sprite=True)
                    assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                    assert "graphics/object_events/pics/people/boy_2.png" in res["static_verification"]["changed_files"]
                finally:
                    if created_art[0]:
                        m.eyestosee_artifacts_dispatch({"action": "delete", "id": created_art[0]})
                return "sprite_generate(overworld_16x32) -> stage_draft(field.sprite_stage OBJ_EVENT_GFX_BOY_2) -> review_ready"
            exec_task("L85", "long", "3.0 Autonomous NPC/Player Overworld Reskinning (field.sprite_stage)", l85)

            def l86():
                ai_plan = json.dumps({
                    "chapter_title": "Chapter 1: The Stolen Aegis",
                    "design_notes": "Greek Aegean opening arc leading to the Olive Sanctum deity trial.",
                    "milestones": [
                        {"id": "ch1_m1", "title": "Forge 3 Greek Starters", "description": "Create and install 3 Greek-inspired starter Fakemon.", "capability": "mechanics.species_create", "depends": []},
                        {"id": "ch1_m2", "title": "Reskin Starter Village & Temple", "description": "Place custom Greek temple on Littleroot.", "capability": "map.artwork_stage", "depends": ["ch1_m1"]},
                        {"id": "ch1_m3", "title": "Village Head & Rival Opening", "description": "Script the stolen artifact cutscene.", "capability": "adventure.event_create", "depends": ["ch1_m2"]},
                        {"id": "ch1_m4", "title": "First Sanctum Trial & Guardian Boss", "description": "Build trial challenge and deity boss encounter.", "capability": "world.trainer", "depends": ["ch1_m3"]},
                    ],
                })
                def fake_arch_http(prov, path, body=None):
                    if path == "/data/web/search":
                        return {"provider": "linkup", "depth": "standard", "cost": 0.006, "data": [{"name": "Parthenon", "url": "https://example.org/p", "content": "Marble columns"}]}
                    return stop_msg(ai_plan, "arch1")
                with patch.object(m, "syn_ready", return_value=True),                      patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "revision": 1}),                      patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}),                      patch.object(m, "syn_http", side_effect=fake_arch_http):
                    r_ai = m.autopilot_dispatch({"action": "architect", "goal": "Greek region stolen artifact chapter 1 with deity guardian trial", "allow_web_search": True, "allow_sprite_gen": True})
                assert r_ai["ok"] and r_ai["source"] == "chapter_architect_ai" and len(r_ai["milestones"]) == 4 and r_ai["canon_used"] >= 1 and len(r_ai["web_references"]) == 1, r_ai
                r_det = m.autopilot_dispatch({"action": "architect", "goal": "Greek region stolen artifact chapter 1", "use_ai": False})
                assert r_det["ok"] and r_det["source"] == "chapter_architect_deterministic" and len(r_det["milestones"]) == 5, r_det
                return "AI Chapter Architect (4-milestone JSON + canon + web refs) & 5-milestone fallback verified"
            exec_task("L86", "long", "3.0 AI Chapter Architect (Canon + World + Web -> Chapter DAG)", l86)

            def l87():
                srv87 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
                threading.Thread(target=srv87.serve_forever, daemon=True).start()
                u87 = f"http://127.0.0.1:{srv87.server_port}"
                def post87(path, payload):
                    req = urllib.request.Request(u87 + path, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                    try:
                        with urllib.request.urlopen(req, timeout=15) as r:
                            return r.status, json.loads(r.read().decode("utf-8"))
                    except urllib.error.HTTPError as he:
                        return he.code, json.loads(he.read().decode("utf-8"))
                ow = Image.new("RGBA", (16, 32), (40, 90, 180, 255))
                ob = io.BytesIO(); ow.save(ob, format="PNG")
                ob64 = base64.b64encode(ob.getvalue()).decode("ascii")
                try:
                    c_no, _ = post87("/eyestosee/stage-field", {"id": "OBJ_EVENT_GFX_BOY_2", "png": ob64})
                    c_ok, b_ok = post87("/eyestosee/stage-field", {"confirm": True, "id": "OBJ_EVENT_GFX_BOY_2", "png": ob64})
                    assert c_no == 400 and c_ok == 200 and b_ok.get("ok") and isinstance(b_ok.get("command_document"), dict), (c_no, c_ok, b_ok)
                    c_ar, b_ar = post87("/autopilot", {"action": "architect", "goal": "Greek Chapter 1", "use_ai": False})
                    assert c_ar == 200 and len(b_ar["milestones"]) == 5, (c_ar, b_ar)
                    with urllib.request.urlopen(u87 + "/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("ms26AllowWeb", "ms26AllowSprite", "ms26ArchBtn", "3.0 Chapter Director"):
                        assert tok in html, f"Missing 3.0 UI token {tok}"
                    jm = re.search(r'<script id="ms26Boot">(.*?)</script>', html, re.S)
                    assert jm and js_check_delimiters(jm.group(1)), "Unbalanced JS ms26Boot"
                finally:
                    srv87.shutdown(); srv87.server_close()
                return "HTTP /eyestosee/stage-field + /autopilot(architect) + ms26Boot 3.0 UI verified"
            exec_task("L87", "long", "3.0 Live HTTP /eyestosee/stage-field, Chapter Architect & UI", l87)

            def l88():
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "NPC & script clean.", "issues": []}), "v88")
                    turn[0] += 1
                    return tc_msg("stage_draft", {"title": "Add Village Head NPC + Script (out of order)", "operations": [
                        {"op": "map.event_patch", "params": {"id": "MAP_OLDALE_TOWN", "kind": "object_events", "values": {"x": 3, "y": 3, "graphics_id": "OBJ_EVENT_GFX_BOY_2", "script": "Mazora_GreekHead"}}},
                        {"op": "adventure.event_create", "params": {"id": "MAP_OLDALE_TOWN", "label": "Mazora_GreekHead", "steps": [{"kind": "message", "value": "Our relic was stolen!"}]}},
                    ]}, "r88")
                res = run_agent("Add a Village Head NPC on Oldale Town with a new script Mazora_GreekHead.", fh)
                assert turn[0] == 1 and res["crucible_status"] == "review_ready", res
                ch = set(res["static_verification"]["changed_files"])
                assert {"data/maps/OldaleTown/map.json", "data/maps/OldaleTown/scripts.inc"} <= ch, ch
                return "map.event_patch before adventure.event_create auto-reordered & staged on turn 1"
            exec_task("L88", "long", "3.0.1 Auto-Reorder Script Creation Before Event Binding", l88)

            def l89():
                lr_p = root / "data/maps/LittlerootTown/map.json"
                orig_lr = lr_p.read_text()
                turn = [0]
                try:
                    ldoc = json.loads(orig_lr)
                    ldoc["connections"] = [{"map": "MAP_OLDALE_TOWN", "offset": 0, "direction": "up"}]
                    lr_p.write_text(json.dumps(ldoc)); m.ms20_invalidate()
                    def fh(p, u, b):
                        um = b["messages"][-1]["content"]
                        if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                            return stop_msg(json.dumps({"verdict": "pass", "summary": "Map clean.", "issues": []}), "v89")
                        turn[0] += 1
                        if turn[0] == 1:
                            return tc_msg("stage_draft", {"title": "New village on occupied edge", "operations": [
                                {"op": "map.generate", "params": {"template": "MAP_LITTLEROOT_TOWN", "name": "Olympus Hollow", "width": 12, "height": 12, "connection": {"target": "MAP_LITTLEROOT_TOWN", "direction": "down", "offset": 0}}},
                            ]}, "e89_1")
                        err = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                        assert "already has a up connection" in err and "Free connection directions" in err, err
                        return tc_msg("stage_draft", {"title": "New village on free right edge", "operations": [
                            {"op": "map.generate", "params": {"template": "MAP_LITTLEROOT_TOWN", "name": "Olympus Hollow", "width": 12, "height": 12, "connection": {"target": "MAP_LITTLEROOT_TOWN", "direction": "right", "offset": 0}}},
                        ]}, "e89_2")
                    res = run_agent("Create a new map Olympus Hollow connected to Littleroot Town.", fh)
                    assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                finally:
                    lr_p.write_text(orig_lr); m.ms20_invalidate()
                return "Occupied edge -> exact free directions hint -> self-corrected in 1 turn -> review_ready"
            exec_task("L89", "long", "3.0.1 Occupied Map Edge Free-Direction Hint & Self-Recovery", l89)

            def l90():
                run = m.autopilot_create_run({
                    "confirm": True, "goal": "Two-step resume test", "max_usd": 1.0, "max_retries_per_milestone": 1,
                    "milestones": [
                        {"id": "m1", "title": "Buff Eevee HP", "description": "Raise Eevee HP to 60", "depends": []},
                        {"id": "m2", "title": "Buff Eevee Speed", "description": "Raise Eevee Speed to 68", "depends": ["m1"]},
                    ],
                })
                fail_m2 = [True]
                def fh(p, u, b):
                    u0 = next(x["content"] for x in b["messages"] if x.get("role") == "user")
                    if "MILESTONE m1:" in u0:
                        return tc_msg("stage_draft", {"title": "M1 HP", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseHP": 60}}}]}, "rm1")
                    if fail_m2[0]:
                        return stop_msg("Failed m2 on first run", "rm2_bad")
                    return tc_msg("stage_draft", {"title": "M2 Speed", "operations": [{"op": "species.update", "params": {"id": "SPECIES_EEVEE", "values": {"baseSpeed": 68}}}]}, "rm2_ok")
                rows = [{"id": "z-ai/glm-5.3:thinking", "context": 1048576, "max_output": 131072, "vision": True, "reasoning": True, "structured_output": True, "tool_calling": True, "parallel_tool_calls": True}]
                try:
                    with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}),                          patch.dict(os.environ, {"STUDIO_CRUCIBLE_PROTOCOL": "auto", "STUDIO_NATIVE_TOOLS": "1"}),                          patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "api_key": "sk-test", "base_url": "http://127.0.0.1:9", "revision": 1}),                          patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}),                          patch.object(m, "evo_config", return_value={"evolved": True}),                          patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}),                          patch.object(m, "syn_ready", return_value=True),                          patch.object(m, "au_task_guard", return_value=None),                          patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}),                          patch.object(m, "cortex_job_remaining", return_value=24),                          patch.object(m, "syn_http", side_effect=fh):
                        r1 = m.autopilot_run_sync(run["id"])
                        assert r1["status"] == "failed" and r1["milestones"][0]["status"] == "completed" and r1["milestones"][1]["status"] == "failed", r1
                        fail_m2[0] = False
                        res_r = m.autopilot_dispatch({"action": "resume", "id": run["id"], "max_usd": 2.0})
                        assert res_r["ok"], res_r
                        cur = res_r["run"]
                        for _ in range(80):
                            time.sleep(0.08)
                            cur = m.autopilot_load_run(run["id"])
                            if cur["status"] in ("completed", "failed") and not m._AUTOPILOT_ACTIVE.get("run_id"):
                                break
                        assert cur["status"] == "completed" and len(cur["checkpoints"]) == 2 and cur["config"]["max_usd"] == 2.0, cur
                    srv90 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
                    threading.Thread(target=srv90.serve_forever, daemon=True).start()
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{srv90.server_port}/", timeout=5) as r:
                            html = r.read().decode("utf-8")
                        for tok in ("ms26ResumeBtn", "color:#a7f3d0", "#ms26AutopilotModal [hidden]{display:none!important}"):
                            assert tok in html, f"Missing 3.0.1 UI token {tok}"
                        jm = re.search(r'<script id="ms26Boot">(.*?)</script>', html, re.S)
                        assert jm and js_check_delimiters(jm.group(1)), "Unbalanced ms26Boot"
                    finally:
                        srv90.shutdown(); srv90.server_close()
                finally:
                    for _ in range(30):
                        if not m._AUTOPILOT_ACTIVE.get("run_id"):
                            break
                        time.sleep(0.05)
                    m.autopilot_dispatch({"action": "delete", "id": run["id"]})
                return "Autopilot resume preserved M1 + completed M2 (host_root pinned) + readable log & [hidden] UI verified"
            exec_task("L90", "long", "3.0.1 Autopilot Resume/Retry Failed + Readable Log & [hidden] UI", l90)

            def l91():
                # 3.0.2: map.paint duplicate (x,y) auto-dedup + walkable paint over existing event + confirm_events strip!
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "Littleroot reskin clean.", "issues": []}), "v91")
                    turn[0] += 1
                    # Littleroot has NPC at (3,2) & warp at (5,2); duplicate (3,2) and walkable tile over both + confirm_events=True!
                    return tc_msg("stage_draft", {"title": "Reskin Delphos Village square", "operations": [
                        {"op": "map.paint", "params": {
                            "id": "MAP_LITTLEROOT_TOWN", "confirm_events": True,
                            "cells": [
                                {"x": 3, "y": 2, "tile": 2, "collision": 0},
                                {"x": 3, "y": 2, "tile": 3, "collision": 0},
                                {"x": 5, "y": 2, "tile": 3, "collision": 0},
                                {"x": 2, "y": 2, "tile": 3, "collision": 0},
                            ],
                        }},
                    ]}, "p91")
                res = run_agent("Reskin Littleroot Town ground tiles around the NPC and warp.", fh)
                assert turn[0] == 1 and res["crucible_status"] == "review_ready", res
                assert "data/layouts/LittlerootTown/map.bin" in res["static_verification"]["changed_files"]
                return "Duplicate (3,2) merged + walkable paint over NPC/warp + confirm_events passed on turn 1"
            exec_task("L91", "long", "3.0.2 map.paint Auto-Dedup & Safe Walkable Event-Tile Reskin", l91)

            def l92():
                # 3.0.2: Solid/blocked map.paint over event rejects with exact (x,y) coords & self-recovers on turn 2!
                turn = [0]
                def fh(p, u, b):
                    um = b["messages"][-1]["content"]
                    if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                        return stop_msg(json.dumps({"verdict": "pass", "summary": "OK.", "issues": []}), "v92")
                    turn[0] += 1
                    if turn[0] == 1:
                        return tc_msg("stage_draft", {"title": "Blocked paint on NPC", "operations": [
                            {"op": "map.paint", "params": {"id": "MAP_LITTLEROOT_TOWN", "cells": [{"x": 3, "y": 2, "tile": 2, "collision": 1}]}},
                        ]}, "s92_1")
                    err = next(x["content"] for x in reversed(b["messages"]) if x.get("role") == "tool")
                    assert "(3,2" in err, err
                    return tc_msg("stage_draft", {"title": "Move obstacle beside NPC", "operations": [
                        {"op": "map.paint", "params": {"id": "MAP_LITTLEROOT_TOWN", "cells": [{"x": 2, "y": 2, "tile": 2, "collision": 1}]}},
                    ]}, "s92_2")
                res = run_agent("Place a solid statue in Littleroot Town.", fh)
                assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                return "Blocked paint over NPC reported exact (3,2) coord -> self-recovered on turn 2"
            exec_task("L92", "long", "3.0.2 Solid Paint Over Event Exact Coords & 1-Turn Recovery", l92)

            def l93():
                # 3.0.2: artwork1542 clones animated secondary tileset (InitTilesetAnim_Petalburg -> NULL) + exact event overlap coords!
                hdr_p = root / "src/data/tilesets/headers.h"
                orig_hdr = hdr_p.read_text()
                try:
                    hdr_p.write_text(orig_hdr.replace(".callback = NULL", ".callback = InitTilesetAnim_Petalburg"))
                    b_im = Image.new("RGBA", (32, 32), (235, 225, 200, 255))
                    bb = io.BytesIO(); b_im.save(bb, format="PNG")
                    b64 = base64.b64encode(bb.getvalue()).decode("ascii")
                    # First try overlapping Littleroot NPC at (3,2) -> must give exact (3,2) hint!
                    try:
                        m.map_artwork_stage({"id": "MAP_LITTLEROOT_TOWN", "name": "DelphosShrine", "png": b64, "x": 2, "y": 2, "width_px": 32, "height_px": 32, "confirm": True}, dry_run=True)
                        raise AssertionError("Should reject building overlapping NPC at (3,2)")
                    except ValueError as ve:
                        assert "(3,2" in str(ve), ve
                    # Now place at clear (0,4) on animated Petalburg secondary tileset -> must succeed & null callback!
                    doc = {"format": "mazora-command", "version": 1, "profile_id": m.PROFILE_ID, "title": "Stage Greek Shrine on Animated Petalburg", "operations": [
                        {"op": "map.artwork_stage", "payload": {"id": "MAP_LITTLEROOT_TOWN", "name": "DelphosShrine", "png": b64, "x": 0, "y": 4, "width_px": 32, "height_px": 32, "confirm": True}},
                    ]}
                    prev = m.command_preview({"text": json.dumps(doc), "attachments": [], "advanced": False})
                    hdr_diff = next(c["diff"] for c in prev["changes"] if c["path"] == "src/data/tilesets/headers.h")
                    assert "gTileset_MazoraDelphosShrine" in hdr_diff and ".callback = NULL" in hdr_diff, hdr_diff
                finally:
                    hdr_p.write_text(orig_hdr)
                return "Animated Petalburg secondary tileset cloned with .callback = NULL + exact (3,2) overlap hint verified"
            exec_task("L93", "long", "3.0.2 Animated Secondary Tileset Clone & Exact Overlap Hint", l93)

            def l94():
                # 3.0.2: Live Refresh Film telemetry (/autopilot get live_activity) + gray-out Start button UI checks!
                run = m.autopilot_create_run({"confirm": True, "goal": "Live film check", "max_usd": 1.0, "milestones": [{"id": "m1", "title": "Step", "description": "Do step", "depends": []}]})
                try:
                    m._AUTOPILOT_ACTIVE.update(run_id=run["id"], milestone_id="m1", attempt=1, attempt_t0=time.monotonic() - 5.0)
                    m.EVO_JOB.clear()
                    m.EVO_JOB.update(status="running", events=[{"label": "Tool web_search", "detail": "ancient Greek Doric temple", "at": time.time()}])
                    resp = m.autopilot_dispatch({"action": "get", "id": run["id"]})
                    assert resp["active"] is True and resp["live_activity"]["milestone_id"] == "m1" and resp["live_activity"]["elapsed_s"] >= 4.0, resp
                    assert any("web_search" in ln for ln in resp["live_activity"]["lines"]), resp["live_activity"]
                finally:
                    m._AUTOPILOT_ACTIVE.update(run_id=None, milestone_id="", attempt=0, attempt_t0=0.0)
                    m.EVO_JOB["status"] = "done"
                    m.autopilot_dispatch({"action": "delete", "id": run["id"]})
                srv94 = m.ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
                threading.Thread(target=srv94.serve_forever, daemon=True).start()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{srv94.server_port}/", timeout=5) as r:
                        html = r.read().decode("utf-8")
                    for tok in ("ms26-live-pill", "ms26-live-dot", "Autopilot Running...", "startBtn.disabled=running", "LIVE PORYGON-Z STREAM", "r.live_activity"):
                        assert tok in html, f"Missing 3.0.2 UI token {tok}"
                    sm = re.search(r'<style id="ms26Style">(.*?)</style>', html, re.S)
                    assert sm and re.sub(r"/\*.*?\*/", "", sm.group(1), flags=re.S).count("{") == re.sub(r"/\*.*?\*/", "", sm.group(1), flags=re.S).count("}"), "Unbalanced ms26Style"
                    jm = re.search(r'<script id="ms26Boot">(.*?)</script>', html, re.S)
                    assert jm and js_check_delimiters(jm.group(1)), "Unbalanced ms26Boot"
                finally:
                    srv94.shutdown(); srv94.server_close()
                return "Live refresh film telemetry + Start Autopilot disabled gray-out + ms26Style/ms26Boot verified"
            exec_task("L94", "long", "3.0.2 Live Refresh Film Stream & Start Button Gray-Out UI", l94)

            def l95():
                # 3.0.3: 2 custom buildings (map.artwork_stage) + 2 overlapping map.paint ops emitted AFTER buildings -> auto-merged & auto-ordered!
                b1 = Image.new("RGBA", (32, 32), (242, 234, 218, 255))
                b2 = Image.new("RGBA", (32, 32), (55, 118, 212, 255))
                buf1, buf2 = io.BytesIO(), io.BytesIO()
                b1.save(buf1, format="PNG"); b2.save(buf2, format="PNG")
                ed = m.eyestosee_dir(); ed.mkdir(parents=True, exist_ok=True)
                ids = ("es_grk_house01", "es_grk_temple2")
                for aid, raw_b in zip(ids, (buf1.getvalue(), buf2.getvalue())):
                    (ed / f"{aid}.json").write_text(json.dumps({"id": aid, "profile_id": m.PROFILE_ID, "preset": "building"}))
                    (ed / f"{aid}_raw.png").write_bytes(raw_b)
                turn = [0]
                try:
                    def fh(p, u, b):
                        um = b["messages"][-1]["content"]
                        if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                            return stop_msg(json.dumps({"verdict": "pass", "summary": "2 Greek buildings + plaza look crisp.", "issues": []}), "v95")
                        turn[0] += 1
                        return tc_msg("stage_draft", {"title": "Delphos Village full reskin", "operations": [
                            {"op": "map.artwork_stage", "params": {"id": "MAP_OLDALE_TOWN", "name": "DelphosHouse", "artifact_id": ids[0], "x": 0, "y": 4, "width_px": 32, "height_px": 32}},
                            {"op": "map.artwork_stage", "params": {"id": "MAP_OLDALE_TOWN", "name": "DelphosTemple", "artifact_id": ids[1], "x": 4, "y": 4, "width_px": 32, "height_px": 32}},
                            {"op": "map.paint", "params": {"id": "MAP_OLDALE_TOWN", "cells": [{"x": 0, "y": 4, "tile": 2, "collision": 0}, {"x": 2, "y": 3, "tile": 2, "collision": 0}]}},
                            {"op": "map.paint", "params": {"id": "MAP_OLDALE_TOWN", "cells": [{"x": 2, "y": 3, "tile": 3, "collision": 0}, {"x": 3, "y": 3, "tile": 3, "collision": 0}]}},
                        ]}, "r95")
                    res = run_agent("Reskin Oldale into Delphos Village with two custom Greek buildings and stone plaza paths.", fh)
                    assert turn[0] == 1 and res["crucible_status"] == "review_ready", res
                    ops_out = [o["op"] for o in res["command"]["operations"]]
                    assert ops_out == ["map.paint", "map.artwork_stage", "map.artwork_stage"], ops_out
                finally:
                    for aid in ids:
                        m.eyestosee_artifacts_dispatch({"action": "delete", "id": aid})
                return "2 map.paint merged + reordered before 2 stacked map.artwork_stage -> review_ready on turn 1"
            exec_task("L95", "long", "3.0.3 Multi-Building Footprint + Auto-Merge & Paint-Before-Art Order", l95)

            def l96():
                # 3.0.3: Two physically overlapping map.artwork_stage buildings still rejected & self-recovered on turn 2!
                b1 = Image.new("RGBA", (32, 32), (242, 234, 218, 255))
                buf1 = io.BytesIO(); b1.save(buf1, format="PNG")
                ed = m.eyestosee_dir(); ed.mkdir(parents=True, exist_ok=True)
                aid = "es_grk_ovlp01"
                (ed / f"{aid}.json").write_text(json.dumps({"id": aid, "profile_id": m.PROFILE_ID, "preset": "building"}))
                (ed / f"{aid}_raw.png").write_bytes(buf1.getvalue())
                turn = [0]
                try:
                    def fh(p, u, b):
                        um = b["messages"][-1]["content"]
                        if isinstance(um, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in um):
                            return stop_msg(json.dumps({"verdict": "pass", "summary": "Separated buildings OK.", "issues": []}), "v96")
                        turn[0] += 1
                        if turn[0] == 1:
                            return tc_msg("stage_draft", {"title": "Overlapping buildings", "operations": [
                                {"op": "map.artwork_stage", "params": {"id": "MAP_OLDALE_TOWN", "name": "BldgA", "artifact_id": aid, "x": 0, "y": 4, "width_px": 32, "height_px": 32}},
                                {"op": "map.artwork_stage", "params": {"id": "MAP_OLDALE_TOWN", "name": "BldgB", "artifact_id": aid, "x": 1, "y": 4, "width_px": 32, "height_px": 32}},
                            ]}, "ov1")
                        return tc_msg("stage_draft", {"title": "Separated buildings", "operations": [
                            {"op": "map.artwork_stage", "params": {"id": "MAP_OLDALE_TOWN", "name": "BldgA", "artifact_id": aid, "x": 0, "y": 4, "width_px": 32, "height_px": 32}},
                            {"op": "map.artwork_stage", "params": {"id": "MAP_OLDALE_TOWN", "name": "BldgB", "artifact_id": aid, "x": 4, "y": 4, "width_px": 32, "height_px": 32}},
                        ]}, "ov2")
                    res = run_agent("Place two Greek buildings in Oldale Town.", fh)
                    assert turn[0] == 2 and res["crucible_status"] == "review_ready", res
                finally:
                    m.eyestosee_artifacts_dispatch({"action": "delete", "id": aid})
                return "Overlapping building footprint caught -> self-recovered cleanly on turn 2"
            exec_task("L96", "long", "3.0.3 Overlapping Building Footprint Catch & 1-Turn Recovery", l96)

            def l97():
                # 3.0.3: Autopilot deadline floor (>=600s even if task_seconds=180), max_minutes=45, & fast sprite_generate skipping redundant intermediate Vision QA!
                run = m.autopilot_create_run({"confirm": True, "goal": "Budget & speed check", "milestones": [{"id": "m1", "title": "Check", "description": "Check", "depends": []}]})
                assert run["config"]["max_minutes"] == 45, run["config"]
                m.autopilot_dispatch({"action": "delete", "id": run["id"]})
                seen_dl = [0.0]
                def fake_inner_plan(prompt, att, mode, hist):
                    seen_dl[0] = getattr(m._AU_LOCAL, "deadline", 0.0) - time.monotonic()
                    return {"answer": "ok"}
                m._AUTOPILOT_ACTIVE["run_id"] = "fake_run_123"
                vqa_called = [0]
                gen_im = Image.new("RGB", (192, 192), (255, 0, 255))
                for y in range(40, 150):
                    for x in range(40, 150):
                        gen_im.putpixel((x, y), (45, 195, 165))
                gb = io.BytesIO(); gen_im.save(gb, format="PNG")
                gb64 = base64.b64encode(gb.getvalue()).decode("ascii")
                def fake_sg_http(prov, path, body=None):
                    if path == "/images/generations":
                        return {"data": [{"b64_json": gb64}], "usage": {"cost": 0, "currency": "USD"}}
                    vqa_called[0] += 1
                    return stop_msg(json.dumps({"verdict": "pass", "summary": "ok", "issues": []}), "v97")
                try:
                    with patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 180, "pool": {}}),                          patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "revision": 1}),                          patch.object(m, "_AU_PLAN", side_effect=fake_inner_plan):
                        m.cog_plan("test", [], "fast", [])
                    with patch.object(m, "evo_config", return_value={"evolved": True}),                          patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}),                          patch.object(m, "syn_http", side_effect=fake_sg_http):
                        sg_out = m.eyestosee_generate_sprite({"prompt": "Greek temple", "preset": "building", "model": "qwen-image"}, allow_sprite_gen=True, cloud=True)
                    m.eyestosee_artifacts_dispatch({"action": "delete", "id": sg_out["artifact_id"]})
                finally:
                    m._AUTOPILOT_ACTIVE["run_id"] = None
                assert seen_dl[0] >= 595.0 and vqa_called[0] == 0, (seen_dl[0], vqa_called[0])
                return f"Autopilot 600s deadline floor ({seen_dl[0]:.0f}s) + max_minutes=45 + 0 redundant sprite VQA calls verified"
            exec_task("L97", "long", "3.0.3 Autopilot 600s Milestone Floor & Redundant Sprite VQA Skip", l97)

            def l98():
                # 3.0.3: Multi-map custom artwork in ONE cumulative transaction (Littleroot + Oldale) + multi-Fakemon footprints!
                b1 = Image.new("RGBA", (32, 32), (240, 232, 215, 255))
                b2 = Image.new("RGBA", (32, 32), (60, 120, 210, 255))
                buf1, buf2 = io.BytesIO(), io.BytesIO()
                b1.save(buf1, format="PNG"); b2.save(buf2, format="PNG")
                p1 = base64.b64encode(buf1.getvalue()).decode("ascii")
                p2 = base64.b64encode(buf2.getvalue()).decode("ascii")
                doc = {
                    "format": "mazora-command", "version": 1, "profile_id": m.PROFILE_ID,
                    "title": "Cumulative Chapter 1: Artwork on 2 Different Maps",
                    "operations": [
                        {"op": "map.artwork_stage", "payload": {"id": "MAP_LITTLEROOT_TOWN", "name": "DelphosShrine", "png": p1, "x": 0, "y": 4, "width_px": 32, "height_px": 32, "confirm": True}},
                        {"op": "map.artwork_stage", "payload": {"id": "MAP_OLDALE_TOWN", "name": "SanctumAltar", "png": p2, "x": 4, "y": 4, "width_px": 32, "height_px": 32, "confirm": True}},
                    ],
                }
                prev = m.command_preview({"text": json.dumps(doc), "attachments": [], "advanced": False})
                ch = {c["path"] for c in prev["changes"]}
                assert "data/tilesets/secondary/mazora_delphosshrine/tiles.png" in ch and "data/tilesets/secondary/mazora_sanctumaltar/tiles.png" in ch, ch
                br_mod = sys.modules["crucible_bridge"]
                fp1 = br_mod.operation_footprint("mechanics.species_create", {"name": "Oliveling", "identifier": "OLIVELING"})
                fp2 = br_mod.operation_footprint("mechanics.species_create", {"name": "Pyrofawn", "identifier": "PYROFAWN"})
                assert fp1 and fp2 and not (fp1 & fp2), (fp1, fp2)
                return "2-map cumulative artwork1542_final (shared headers.h) + disjoint multi-Fakemon footprints verified"
            exec_task("L98", "long", "3.0.3 Multi-Map Cumulative Artwork Final Check & Multi-Fakemon Footprints", l98)

            def l99():
                # 3.0.4: world.starters + mechanics.species_create atomic chaining (even if world.starters precedes species_create!) + 50,000 daily request cap!
                sc_p = root / "src/starter_choose.c"
                sc_p.write_text(
                    "#define GRASS_STARTER (IS_FRLG ? SPECIES_EEVEE : SPECIES_EEVEE)\n"
                    "#define FIRE_STARTER  (IS_FRLG ? SPECIES_EEVEE : SPECIES_EEVEE)\n"
                    "#define WATER_STARTER (IS_FRLG ? SPECIES_EEVEE : SPECIES_EEVEE)\n"
                )
                try:
                    # Validate future_species directly on world_starters()
                    r_ws = m.world_starters({"original": ["SPECIES_EEVEE", "SPECIES_EEVEE", "SPECIES_EEVEE"], "starters": ["SPECIES_OLIVELING", "SPECIES_PYROFAWN", "SPECIES_AEGEAFIN"]}, validate_only=True, future_species={"SPECIES_OLIVELING", "SPECIES_PYROFAWN", "SPECIES_AEGEAFIN"})
                    assert r_ws["message"] == "Starter validation passed.", r_ws
                    # Verify UI + backend accept 10000 daily requests
                    with patch.object(m, "evo_config", return_value={"evolved": True}):
                        lim_r = m.evo_dispatch({"action": "synapse", "op": "limits", "profile_id": m.PROFILE_ID, "daily_requests": 10000, "daily_usd": "25.00", "confirm": True})
                    assert lim_r["ledger"]["limits"]["daily_requests"] == 10000, lim_r["ledger"]["limits"]
                    # Reset back to default 5000
                    with patch.object(m, "evo_config", return_value={"evolved": True}):
                        m.evo_dispatch({"action": "synapse", "op": "limits", "profile_id": m.PROFILE_ID, "daily_requests": 5000, "daily_usd": "1.50", "confirm": True})
                finally:
                    sc_p.unlink(missing_ok=True)
                return "world.starters future_species preflight + 5000 default / 10000 saved daily_requests limit verified"
            exec_task("L99", "long", "3.0.4 Atomic New-Starter Preflight & 5,000/50,000 Daily Request Cap", l99)

            def l100():
                # 3.0.4: mn93_sse EOF flush + finish_reason without [DONE] + [DONE] with complete tool_calls & null finish_reason + genuine drop still incomplete!
                # Case A: finish_reason="stop" without trailing [DONE] and without final blank line
                raw_a = b'data: {"choices":[{"index":0,"delta":{"content":"Hello Greece!"},"finish_reason":"stop"}]}\n'
                out_a = m.mn93_sse(io.BytesIO(raw_a), 10)
                assert not out_a.get("_mn93_incomplete") and out_a["choices"][0]["finish_reason"] == "stop" and out_a["choices"][0]["message"]["content"] == "Hello Greece!", out_a
                # Case B: complete JSON tool_call + [DONE] with finish_reason=None
                raw_b = (
                    ("data: " + json.dumps({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "tc1", "type": "function", "function": {"name": "species", "arguments": json.dumps({"query": "Eevee"})}}]}, "finish_reason": None}]}) + "\n\n").encode()
                    + b"data: [DONE]\n"
                )
                out_b = m.mn93_sse(io.BytesIO(raw_b), 10)
                assert not out_b.get("_mn93_incomplete") and out_b["choices"][0]["finish_reason"] == "tool_calls" and out_b["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "species", out_b
                # Case C: genuine mid-stream drop (truncated JSON, no finish_reason, no [DONE]) -> MUST stay _mn93_incomplete=True!
                raw_c = b'data: {"choices":[{"index":0,"delta":{"content":"Halfway"},"finish_reason":null}]}\n\n'
                out_c = m.mn93_sse(io.BytesIO(raw_c), 10)
                assert out_c.get("_mn93_incomplete") is True, out_c
                return "SSE EOF flush + no-[DONE] finish_reason + [DONE] tool_call inference + genuine-drop guard all verified"
            exec_task("L100", "long", "3.0.4 SSE Stream Completion Hardening (NanoGPT/GLM-5.3)", l100)

            # 3.0.5 regressions use actual native contracts and isolated fixtures.
            def ap_fake(run, fh, *, single_step=False,priced=False):
                rows = [{"id": "z-ai/glm-5.3:thinking", "context": 1048576, "max_output": 131072, "vision": True, "reasoning": True, "structured_output": True, "tool_calling": True, "parallel_tool_calls": True}]
                if priced:rows[0].update(input_usd_m='2',output_usd_m='4')
                with patch.object(m, "prism_snapshot", return_value={"rows": rows, "unavailable": []}), \
                     patch.dict(os.environ, {"STUDIO_CRUCIBLE_PROTOCOL": "auto", "STUDIO_NATIVE_TOOLS": "1"}), \
                     patch.object(m, "syn_config", return_value={"provider": "nano", "model": "z-ai/glm-5.3:thinking", "revision": 1}), \
                     patch.object(m, "prism_config", return_value={"mode": "manual", "native_tools": True, "extended": False, "task_seconds": 120, "pool": {}}), \
                     patch.object(m, "evo_config", return_value={"evolved": True}), \
                     patch.object(m, "cortex_readiness", return_value={"usable": True, "message": "Ready"}), \
                     patch.object(m, "syn_ready", return_value=True), \
                     patch.object(m, "au_task_guard", return_value=None), \
                     patch.object(m, "cortex_limits", return_value={"daily_requests": 500, "daily_usd": "50.00"}), \
                     patch.object(m, "cortex_job_remaining", return_value=24), \
                     patch.object(m, "syn_http", side_effect=fh):
                    return m.autopilot_run_sync(run["id"], single_step=single_step)

            def ap_new(goal, count=1, **opts):
                return m.autopilot_create_run({"confirm": True, "goal": goal, "max_usd": 1.0,
                    "milestones": [{"id": f"m{i}", "title": f"Step {i}", "description": goal, "depends": [f"m{i-1}"] if i>1 else []} for i in range(1,count+1)], **opts})

            def l101():
                run=ap_new("Create village head and rival dialogue for chapter one")
                orig=m.command_snapshot(root); calls=[]
                def fh(p,u,b):
                    if isinstance(b["messages"][-1]["content"],list):
                        return stop_msg(json.dumps({"verdict":"pass","summary":"OK","issues":[]}),"v101")
                    calls.append(1)
                    return tc_msg("stage_draft",{"title":"Village head and rival","operations":[
                        {"op":"map.event_patch","params":{"id":"MAP_LITTLEROOT_TOWN","kind":"object_events","x":4,"y":3,"graphics_id":"OBJ_EVENT_GFX_BOY_2","script":"Mazora_Rival101","trainer_type":"TRAINER_TYPE_NORMAL","trainer_sight_or_berry_tree_id":0}},
                        {"op":"adventure.event_create","params":{"id":"MAP_LITTLEROOT_TOWN","label":"Mazora_Rival101","steps":[{"kind":"message","value":"Race you to the temple!"}]}},
                        {"op":"adventure.event_create","params":{"id":"MAP_LITTLEROOT_TOWN","label":"Mazora_Head101","binding":{"kind":"object_events","index":0,"label":"Mazora_Head101"},"steps":[{"kind":"message","value":"The relic was stolen!"}]}}
                    ]},"l101")
                try:
                    out=ap_fake(run,fh)
                    assert out["status"]=="completed" and len(calls)==1,out["error"]
                    delta=m._ap_checkpoint_changes(out,root)
                    events=json.loads(delta["data/maps/LittlerootTown/map.json"])["object_events"]
                    assert events[0]["script"]=="Mazora_Head101" and events[-1]["script"]=="Mazora_Rival101" and events[-1]["trainer_type"]=="TRAINER_TYPE_NONE",events
                    assert m.command_snapshot(root)==orig
                    return "All three screenshot failures resolved together on the first scripted Autopilot decision; actual staged NPC and bindings verified"
                finally:m.autopilot_dispatch({"action":"delete","id":run["id"]})
            exec_task("L101","long","3.0.5 Screenshot replay: flat NPC, scene binding label, trainer enum, scoped rebind",l101)

            def l102():
                turns=[]; orig=(root/"data/maps/LittlerootTown/map.json").read_bytes()
                def fh(p,u,b):
                    if isinstance(b["messages"][-1]["content"],list):
                        return stop_msg(json.dumps({"verdict":"pass","summary":"OK","issues":[]}),"v102")
                    turns.append(1)
                    if len(turns)==1:return tc_msg("stage_draft",{"title":"Change dialogue","operations":[{"op":"adventure.event_create","params":{"id":"MAP_LITTLEROOT_TOWN","label":"Mazora_Manual102","binding":{"kind":"object_events","index":0},"steps":[{"kind":"message","value":"Hello!"}]}}]},"l102_1")
                    err=next(x["content"] for x in reversed(b["messages"]) if x["role"]=="tool")
                    assert "Existing event binding protected" in err,err
                    return tc_msg("stage_draft",{"title":"Add separate NPC","operations":[
                        {"op":"adventure.event_create","params":{"id":"MAP_LITTLEROOT_TOWN","label":"Mazora_Manual102","steps":[{"kind":"message","value":"Hello!"}]}},
                        {"op":"map.event_patch","params":{"id":"MAP_LITTLEROOT_TOWN","kind":"object_events","values":{"x":4,"y":3,"graphics_id":"OBJ_EVENT_GFX_BOY_2","script":"Mazora_Manual102"}}}]},"l102_2")
                res=run_agent("Add a new greeting NPC in Littleroot.",fh)
                assert res["crucible_status"]=="review_ready" and len(turns)==2,res
                assert not any((o.get("payload") or {}).get("binding") for o in res["command"]["operations"])
                assert (root/"data/maps/LittlerootTown/map.json").read_bytes()==orig
                assert not getattr(m._AU_LOCAL,"autopilot_rebind",False)
                return "Manual protection remained intact; returned actionable correction and staged unrelated new NPC on turn 2"
            exec_task("L102","long","3.0.5 Manual-chat protected binding safe self-correction",l102)

            def l103():
                import crucible_contracts as c
                ops=m._CRUCIBLE_BRIDGE.configure(m)
                for params,needle in [
                    ({"id":"MAP_OLDALE_TOWN","kind":"object_events","x":3,"values":{"x":4}},"conflicting flat and nested"),
                    ({"id":"MAP_OLDALE_TOWN","kind":"object_events","values":{"x":3,"y":3,"graphics_id":"OBJ_EVENT_GFX_BOY_2","script":"0x0","trainer_type":"TRAINER_TYPE_NORMAL","trainer_sight_or_berry_tree_id":4}},"zero sight"),
                    ]:
                    try:c.resolve_native(m,{"op":"map.event_patch","params":params},ops,set(),lambda _:None)
                    except ValueError as exc:assert needle in str(exc),str(exc)
                    else:raise AssertionError("Ambiguous/dangerous adapter input accepted")
                try:c.resolve_native(m,{"op":"adventure.event_create","params":{"id":"MAP_LITTLEROOT_TOWN","label":"Mazora_A","binding":{"kind":"object_events","index":0,"label":"Mazora_B"},"steps":[]}},ops,set(),lambda _:None)
                except ValueError as exc:assert "conflicts with scene label" in str(exc),str(exc)
                else:raise AssertionError("Conflicting binding label accepted")
                return "No lossy normalization of conflicting values, different labels or sight-triggered trainers"
            exec_task("L103","long","3.0.5 Strict adapter conflict / special trainer guards",l103)

            def l104():
                run=ap_new("Edit Eevee stats")
                try:
                    m._AUTOPILOT_ACTIVE.update(run_id=run["id"],pause=False,cancel=False)
                    def fake(*a,**k):
                        m._AUTOPILOT_ACTIVE["pause"]=True
                        return {"crucible_status":"model_report","reason":"Try again"}
                    with patch.object(m,"cog_plan",side_effect=fake) as f:out=m.autopilot_run_sync(run["id"])
                    assert f.call_count==1 and out["status"]=="paused" and out["milestones"][0]["status"]=="pending",out["error"]
                    return "Pause during failed attempt prevented another inference and left milestone resumable"
                finally:
                    m._AUTOPILOT_ACTIVE.update(run_id=None,pause=False,cancel=False,host_root=None)
                    m.autopilot_dispatch({"action":"delete","id":run["id"]})
            exec_task("L104","long","3.0.5 Pause during failed milestone",l104)

            def l105():
                run=ap_new("Two dependent Eevee edits",2)
                orig=m.command_snapshot(root); seen=[]
                def fh(p,u,b):
                    msg=next(x["content"] for x in b["messages"] if x["role"]=="user")
                    if "MILESTONE m1:" in msg:vals={"baseHP":71};seen.append("m1")
                    else:
                        assert m.scan()["SPECIES_EEVEE"][3]["baseHP"] in ("71",71),m.scan()["SPECIES_EEVEE"][3]
                        vals={"baseSpeed":79};seen.append("m2")
                    return tc_msg("stage_draft",{"title":"Eevee edit","operations":[{"op":"species.update","params":{"id":"SPECIES_EEVEE","values":vals}}]},"l105_"+str(len(seen)))
                try:
                    a=ap_fake(run,fh,single_step=True);assert a["status"]=="paused" and a["byte_checkpoint"],a["error"]
                    saved=a["byte_checkpoint"]["sha256"]
                    calls=[]
                    preview=m.command_preview
                    def trace(d):
                        calls.append(json.loads(d["text"])["title"]);return preview(d)
                    with patch.object(m,"command_preview",side_effect=trace):
                        b=ap_fake(run,fh)
                    assert b["status"]=="completed" and seen==["m1","m2"] and len(calls)==1 and all("replay" not in x.lower() and "recovery" not in x.lower() for x in calls), (b["error"],seen,calls)
                    assert b["byte_checkpoint"]["sha256"]!=saved and m.command_snapshot(root)==orig
                    expected=m._ap_checkpoint_changes(b,root)
                    with patch.object(m,"command_preview",side_effect=AssertionError("Flattened replay not allowed")):
                        sf=m.autopilot_stage_final(run["id"])
                    assert m.COMMAND_PLAN["changes"]==expected and sf["preview"]["token"]==m.COMMAND_PLAN["token"]
                    try:m.command_apply({"token":sf["preview"]["token"],"confirm":False})
                    except ValueError as exc:assert "approval" in str(exc).lower()
                    else:raise AssertionError("Unapproved live write")
                    assert m.command_snapshot(root)==orig
                    return "Resume restored concrete bytes, did not replay completed milestone; final preview equals checkpoint and needs approval"
                finally:
                    m.COMMAND_PLAN=None
                    m.autopilot_dispatch({"action":"delete","id":run["id"]})
            exec_task("L105","long","3.0.5 Durable cumulative checkpoint + exact final preview",l105)

            def l106():
                run=ap_new("Change Eevee HP then inspect second milestone",2)
                def fh(p,u,b):
                    return tc_msg("stage_draft",{"title":"Eevee HP","operations":[{"op":"species.update","params":{"id":"SPECIES_EEVEE","values":{"baseHP":72}}}]},"l106")
                path=root/"src/data/pokemon/species_info.h";before=path.read_bytes()
                try:
                    a=ap_fake(run,fh,single_step=True);assert a["status"]=="paused",a["error"]
                    cp=m._ap_checkpoint_path(a,a["byte_checkpoint"]["id"]);raw=cp.read_bytes()
                    cp.write_bytes(raw+b"corrupt")
                    try:m.autopilot_stage_final(run["id"])
                    except ValueError as exc:assert "fingerprint mismatch" in str(exc),str(exc)
                    else:raise AssertionError("Corrupt checkpoint accepted")
                    cp.write_bytes(raw)
                    path.write_bytes(before+b"\n")
                    try:m.autopilot_stage_final(run["id"])
                    except ValueError as exc:assert "Live project changed" in str(exc),str(exc)
                    else:raise AssertionError("Stale project accepted")
                    return "Checkpoint digest and full baseline drift independently blocked final staging"
                finally:
                    path.write_bytes(before);m.ms20_invalidate()
                    m.autopilot_dispatch({"action":"delete","id":run["id"]})
            exec_task("L106","long","3.0.5 Tampered checkpoint and stale live baseline rejection",l106)

            def l107():
                run=ap_new("Inspect Eevee and change HP",max_usd=.25)
                calls=[]
                def fh(p,u,b):
                    calls.append(1)
                    resp=tc_msg("species",{"query":"Eevee"},"l107")
                    resp["usage"]["cost"]=.30
                    return resp
                try:
                    out=ap_fake(run,fh)
                    assert len(calls)==1 and out["status"]=="paused" and out["total_calls"]==1 and abs(out["total_cost_usd"]-.30)<.0000001, (calls,out["error"],out["total_cost_usd"])
                    return "Spend cap checked BEFORE next provider call inside milestone; actual overshoot of first completed call recorded"
                finally:m.autopilot_dispatch({"action":"delete","id":run["id"]})
            exec_task("L107","long","3.0.5 Intra-milestone provider spend cap",l107)

            def l108():
                run=ap_new("Inspect Eevee and change HP")
                calls=[]
                def fh(p,u,b):
                    calls.append(1)
                    res=tc_msg("species",{"query":"Eevee"},"l108")
                    res["usage"].pop("cost");res["usage"].pop("currency")
                    return res
                try:
                    out=ap_fake(run,fh)
                    assert len(calls)==1 and out["status"]=="paused" and out["unknown_cost_calls"]==1 and out["total_calls"]==1,(calls,out["error"])
                    out2=ap_fake(run,fh)
                    assert len(calls)==1 and out2["unknown_cost_calls"]==1 and out2["status"]=="paused"
                    try:m._ap_reconcile_billing(out2,{'reconcile_unknown_usd':0.10})
                    except ValueError:pass
                    else:raise AssertionError('Unconfirmed billing reconciliation accepted')
                    m._ap_reconcile_billing(out2,{'reconcile_unknown_usd':0.10,'confirm_billing_review':True})
                    assert out2['unknown_cost_calls']==0 and abs(m._ap_budget_spend(out2)-0.10)<1e-8 and len(calls)==1
                    return "Unconfirmed charge blocked restart; explicit creator reconciliation accounted exact amount without inference"
                finally:m.autopilot_dispatch({"action":"delete","id":run["id"]})
            exec_task("L108","long","3.0.5 Unconfirmed provider charge survives interruption",l108)

            def l109():
                with patch.object(m,"cortex_begin",side_effect=m.CortexBudgetError("Autopilot spending cap reached")),patch.object(m,"syn_http") as transport:
                    try:m.web_search_read({"query":"architecture"},allow_web_search=True)
                    except m.CortexBudgetError:pass
                    else:raise AssertionError("Web search bypassed reservation")
                    assert transport.call_count==0
                return "Web research cannot transmit if durable ledger reservation fails"
            exec_task("L109","long","3.0.5 No research ledger bypass",l109)

            def l110():
                text="Connect the map edges via world_graph to Route 101."
                assert "map.connection" in m._ap_repair_description(text) and "Route 101" in m._ap_repair_description(text)
                premise="Original mountain community. "*32+"Preserve the hidden second entrance."
                with patch.object(m,"syn_ready",return_value=False):
                    plan=m.autopilot_architect_chapter({"goal":premise,"use_ai":False,"allow_sprite_gen":False})
                assert premise in plan["goal"],plan["goal"]
                return "Legacy read/write plan confusion corrected and full chapter premise retained"
            exec_task("L110","long","3.0.5 Chapter planning contract + untruncated premise",l110)


            def l111():
                run=ap_new('Two dependent edits with legacy checkpoint recovery',2)
                seen=[]
                def fh(p,u,b):
                    msg=next(x['content'] for x in b['messages'] if x['role']=='user')
                    step='m1' if 'MILESTONE m1:' in msg else 'm2';seen.append(step)
                    return tc_msg('stage_draft',{'title':'Legacy edit '+step,'operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':73} if step=='m1' else {'baseSpeed':81}}}]},'l111_'+step)
                try:
                    a=ap_fake(run,fh,single_step=True);assert a['status']=='paused',a['error']
                    m._ap_checkpoint_path(a,a['byte_checkpoint']['id']).unlink()
                    a.pop('byte_checkpoint');a.pop('base_snapshot');m.autopilot_save_run(a)
                    b=ap_fake(run,fh)
                    assert b['status']=='completed' and b['legacy_checkpoint_reconstructed'] and seen==['m1','m2'],(b['error'],seen)
                    sf=m.autopilot_stage_final(run['id']);assert 'Legacy checkpoints reconstructed' in sf['preview']['warning']
                    return 'v3.0.4 run migrated without new inference for completed milestone; provenance warning retained'
                finally:
                    m.COMMAND_PLAN=None;m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L111','long','3.0.5 Legacy run checkpoint migration',l111)

            def l112():
                run=ap_new("Pick two verified unused persistent flags for 'chapter1_started' and 'theft_witnessed', recording their real names.",2)
                orig=m.command_snapshot(root)
                try:
                    got=m._ap_reserve_named_flags(run,run['milestones'][0]);assert len(got)==2,run.get('flag_roles')
                    m.autopilot_save_run(run);restored=m.autopilot_load_run(run['id'])
                    assert m._ap_reserve_named_flags(restored,restored['milestones'][1])==got
                    m._AU_LOCAL.autopilot_context=restored
                    flags=m.story_flags_read({'mode':'unused','limit':200})
                    assert got.isdisjoint({r['symbol'] for r in flags['unused_flags']}) and flags['reserved_for_current_run']==restored['flag_roles']
                    prompt=m._ap_build_milestone_prompt(restored,restored['milestones'][1]);assert all(f in prompt for f in got)
                    assert m.command_snapshot(root)==orig
                    return 'Named flag roles resolved to distinct real unused symbols, persisted and excluded from later unused selection'
                finally:
                    m._AU_LOCAL.autopilot_context=None;m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L112','long','3.0.5 Chapter flag reservation and handoff',l112)

            def l113():
                import crucible_preflight as pf
                path=root/'data/maps/LittlerootTown/map.json';before=path.read_bytes()
                try:
                    d=json.loads(before);d['object_events'][0]['trainer_type']='TRAINER_TYPE_NORMAL';path.write_text(json.dumps(d));m.ms20_invalidate()
                    m._AU_LOCAL.autopilot_rebind=True
                    try:pf.validate_map(m,'map.event_patch',{'id':'MAP_LITTLEROOT_TOWN','kind':'object_events','index':0,'values':{'script':'Mazora_Protected113'}},lambda _:None,('Mazora_Protected113',))
                    except ValueError as exc:assert 'Special event binding protected' in str(exc),str(exc)
                    else:raise AssertionError('Protected existing trainer script was overwritten')
                    return 'Autopilot ordinary-NPC authorization cannot overwrite special trainer bindings'
                finally:
                    m._AU_LOCAL.autopilot_rebind=False;path.write_bytes(before);m.ms20_invalidate()
            exec_task('L113','long','3.0.5 Special event rebind denial',l113)

            def l114():
                turns=[0,0]
                def fh(p,u,b):
                    if isinstance(b['messages'][-1]['content'],list):
                        turns[1]+=1
                        return stop_msg(json.dumps({'verdict':'fail','summary':'Severe visible defect','issues':['Blocked entrance']}),'v114_'+str(turns[1]))
                    turns[0]+=1
                    return tc_msg('stage_draft',{'title':'QA test','operations':[{'op':'map.paint','params':{'id':'MAP_OLDALE_TOWN','cells':[{'x':4,'y':4,'tile':3,'collision':0}]}}]},'l114_'+str(turns[0]))
                def fake_qa(*a,**k):
                    turns[1]+=1
                    return json.dumps({'verdict':'fail','summary':'Severe visible defect','issues':['Blocked entrance']}),{}
                with patch.object(m,'senses_route',return_value={'provider':'nano','model':'qa-fixture'}),patch.object(m._CRUCIBLE_BRIDGE,'_soft_vision_call',side_effect=fake_qa):
                    res=run_agent('Paint a new tile at 4,4 in Oldale Town.',fh)
                assert turns[1]>=2 and res['crucible_status']!='review_ready',(turns,res.get('crucible_status'),res.get('reason'))
                return 'Repeated simulated severe visual failures never become pass after the first retry'
            exec_task('L114','long','3.0.5 Repeated visual QA failures remain unresolved',l114)

            def l115():
                run=ap_new("Inspect Eevee and change HP")
                calls=[]; lookups=[]
                def fh(p,u,b):
                    calls.append(1)
                    if len(calls)==1:
                        ticket=m._CORTEX_LOCAL.ap_ticket
                        m._cortex_record_request_id(ticket,"req_a")
                        res=tc_msg("species",{"query":"Eevee"},"l115")
                        res["usage"].pop("cost");res["usage"].pop("currency")
                        return res
                    return tc_msg("stage_draft",{"title":"Eevee HP","operations":[{"op":"species.update","params":{"id":"SPECIES_EEVEE","values":{"baseHP":72}}}]},"l115b")
                def lookup(rid):
                    lookups.append(rid)
                    assert rid=="req_a"
                    return 12_000_000,None
                try:
                    with patch.object(m,"_nano_billing_lookup_once",side_effect=lookup):
                        out=ap_fake(run,fh)
                    assert out["status"]=="completed" and len(calls)==2 and lookups==["req_a"],(out["error"],calls,lookups)
                    assert out["unknown_cost_calls"]==0 and out["total_calls"]==2 and out["total_cost_usd"]>=.012
                    assert any(e["kind"]=="billing_recovered" for e in out["events"])
                    return "Same active milestone recovered missing charge by request ID, staged successfully, no duplicate inference"
                finally:m.autopilot_dispatch({"action":"delete","id":run["id"]})
            exec_task("L115","long","3.0.6 Missing usage recovered without restarting current milestone",l115)

            def l116():
                run=ap_new("Inspect Eevee and change HP")
                old=getattr(m._AU_LOCAL,"autopilot_context",None)
                try:
                    m._AU_LOCAL.autopilot_context=run;m._AU_LOCAL.autopilot_milestone="m1"
                    with patch.object(m,"cortex_limits",return_value={"daily_requests":500,"daily_usd":"50.00"}),patch.object(m,"cortex_hold",return_value=None):
                        ticket=m.cortex_begin("nano","fixture")
                    m._cortex_record_request_id(ticket,"req_first")
                    m._cortex_record_request_id(ticket,"req_fallback",fallback=True)
                    m.cortex_finish(ticket,"success",{},1)
                    with m.cortex_db(True) as db:
                        db.execute("UPDATE billing_receipts SET next_lookup=0 WHERE ticket=?",(ticket,));db.commit()
                    with patch.object(m,"_nano_billing_lookup_once",return_value=(None,31)) as lk:
                        m._ap_refresh_billing(run);m._ap_refresh_billing(run)
                        assert lk.call_count==1 and lk.call_args.args==("req_fallback",)
                    assert run["unknown_cost_calls"]==1 and run["recoverable_billing_calls"]==1
                    with m.cortex_db(True) as db:
                        db.execute("UPDATE billing_receipts SET next_lookup=0 WHERE ticket=?",(ticket,));db.commit()
                    with patch.object(m,"_nano_billing_lookup_once",return_value=(0,None)) as lk:
                        m._ap_refresh_billing(run);m._ap_refresh_billing(run)
                        assert lk.call_count==1
                    assert run["unknown_cost_calls"]==0 and run["total_cost_usd"]==0 and run["total_calls"]==1
                    return "Fallback ID persisted, delayed 404 not zero, retry interval respected, provider-confirmed zero accepted once"
                finally:
                    m._AU_LOCAL.autopilot_context=old;m._AU_LOCAL.autopilot_milestone=None
                    m.autopilot_dispatch({"action":"delete","id":run["id"]})
            exec_task("L116","long","3.0.6 Durable receipt IDs, delayed billing, explicit zero and deduplication",l116)

            def l117():
                class Reply:
                    def __init__(self,d):self.d=d
                    def __enter__(self):return self
                    def __exit__(self,*a):pass
                    def read(self,n):return json.dumps(self.d).encode()
                class Opener:
                    def __init__(self,d):self.d=d
                    def open(self,req,timeout):
                        assert req.get_method()=="GET" and req.full_url.endswith("/usage/requests/req_test")
                        return Reply(self.d)
                good={"object":"request_billing","request_id":"req_test","cost_scope":"primary_charge","currency":"USD","cost":"0.00123456"}
                with patch.object(m,"syn_credentials",return_value=("https://api.nano-gpt.com/api/v1","fake")):
                    for changes,expected in [({},1234560),({"cost":"0"},0),({"currency":"XNO"},None),({"request_id":"different"},None),({"cost_scope":"other"},None),({"cost":None},None)]:
                        with patch.object(m.urllib.request,"build_opener",return_value=Opener({**good,**changes})):
                            assert m._nano_billing_lookup_once("req_test")== (expected,None)
                return "Actual read-only HTTP contract tested, malformed/mismatched/non-USD receipts rejected"
            exec_task("L117","long","3.0.6 Request billing wire contract",l117)

            def l118():
                # Real native staging of a projected table with private/unmodeled data.
                path=root/'src/data/wild_encounters.json';prev=path.read_bytes()
                sp=root/'src/data/pokemon/extra_encounter_test.h';hp=root/'include/constants/species.h'
                prior_hp=hp.read_bytes() if hp.exists() else None
                original=json.loads(prev)
                table=original['wild_encounter_groups'][0]['encounters'][0]['land_mons']
                table['extra_table_metadata']={'keep':'yes'};table['mons'][0]['extra_slot_metadata']=42
                try:
                    path.write_text(json.dumps(original));hp.write_text('#define SPECIES_NONEDITABLE 111\n#define SPECIES_COUNT 112\n')
                    sp.write_text('[SPECIES_NONEDITABLE] = { .baseHP = 30 },\n')
                    m.ms20_invalidate()
                    assert 'SPECIES_NONEDITABLE' not in m.scan()
                    assert 'SPECIES_NONEDITABLE' in m.encounter_species_ids(m.encounters())
                    current={'encounter_rate':20,'mons':[{k:r[k] for k in ('species','min_level','max_level')} for r in table['mons']]}
                    params={'key':'0:0:land_mons','original':current,'rate':25,'mons':[{'species':'noneditable','min_level':2,'max_level':5},current['mons'][1]]}
                    res=run_agent('Customize exact wild encounter table with Noneditable species',lambda p,u,b:tc_msg('stage_draft',{'title':'Encounter test','operations':[{'op':'world.encounters','params':params}]}))
                    assert res.get('crucible_status')=='review_ready',str(res.get('static_verification') or res.get('reason') or res.get('needs'))
                    payload=res['command']['operations'][0]['payload']
                    assert payload['original']==table and payload['mons'][0]['species']=='SPECIES_NONEDITABLE'
                    assert json.loads(path.read_text())==original
                    # Same adapter must not accept a model's stale original.
                    bad={**params,'original':{**current,'encounter_rate':19}}
                    rv=run_agent('Change encounter rate',lambda p,u,b:tc_msg('stage_draft',{'title':'Stale table','operations':[{'op':'world.encounters','params':bad}]}))
                    assert rv.get('crucible_status')!='review_ready'
                    assert path.read_text()==json.dumps(original)
                    return 'Projected original adapted safely; noneditable declared species resolved; stale original blocked; live fixture unchanged'
                finally:
                    path.write_bytes(prev);sp.unlink(missing_ok=True)
                    if prior_hp is None:hp.unlink(missing_ok=True)
                    else:hp.write_bytes(prior_hp)
                    m.ms20_invalidate()
            exec_task('L118','long','3.0.7 Real encounter contract, private metadata and noneditable species',l118)

            def l119():
                calls=[]
                def fh(p,u,b):
                    calls.append(1)
                    if len(calls)==1:
                        return tc_msg('stage_draft',{'title':'Invalid encounters','operations':[{'op':'world.encounters','params':{'key':'0:0:land_mons','slot_changes':[{'slot':1,'values':{'species':'SPECIES_EEVEE_TYPO'}}]}}]},'bad')
                    text=json.dumps(b['messages'])
                    assert 'SPECIES_EEVEE_TYPO' in text and 'slot 1' in text and 'SPECIES_EEVEE' in text,text[-1000:]
                    return tc_msg('stage_draft',{'title':'Corrected encounters','operations':[{'op':'world.encounters','params':{'key':'0:0:land_mons','rate':26,'slot_changes':[{'slot':1,'values':{'species':'Eevee','max_level':6}}]}}]},'good')
                res=run_agent('Customize wild encounter level and species',fh)
                assert res.get('crucible_status')=='review_ready' and len(calls)==2,(res.get('reason'),res.get('needs'),len(calls))
                assert res['command']['operations'][0]['payload']['mons'][0]['max_level']==6
                return 'Unknown identifier rejected with exact slot and verified alternatives; corrected compact draft passed on next turn'
            exec_task('L119','long','3.0.7 Diagnosable invalid species and compact patch recovery',l119)

            def l120():
                run=ap_new('Edit village, then encounters for this chapter',3)
                seen=[];lookups=[];orig=m.command_snapshot(root)
                def fh(p,u,b):
                    prompt=next(x['content'] for x in b['messages'] if x['role']=='user')
                    mid=next(i for i in ('m1','m2','m3') if f'MILESTONE {i}:' in prompt)
                    seen.append(mid)
                    if mid=='m3':
                        assert m.scan()['SPECIES_EEVEE'][3]['baseHP']=='73' and m.scan()['SPECIES_EEVEE'][3]['baseSpeed']=='81'
                        return tc_msg('stage_draft',{'title':'Encounter milestone','operations':[{'op':'world.encounters','params':{'key':'0:0:land_mons','slot_changes':[{'slot':2,'values':{'min_level':4}}]}}]},'m3')
                    res=tc_msg('stage_draft',{'title':mid,'operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':73} if mid=='m1' else {'baseSpeed':81}}}]},mid)
                    if mid=='m2':
                        m._cortex_record_request_id(m._CORTEX_LOCAL.ap_ticket,'req_boundary')
                        res['usage'].pop('cost');res['usage'].pop('currency')
                    return res
                def lookup(rid):
                    lookups.append(rid)
                    return (None,.01) if len(lookups)==1 else (0,None)
                try:
                    with patch.object(m,'_nano_billing_lookup_once',side_effect=lookup):
                        result=ap_fake(run,fh)
                    assert result['status']=='completed' and seen==['m1','m2','m3'],(result['error'],seen,result['events'][-8:])
                    assert lookups==['req_boundary','req_boundary'] and result['unknown_cost_calls']==0,lookups
                    assert sum(e['kind']=='milestone_transition' for e in result['events'])==2
                    assert m.command_snapshot(root)==orig
                    changes=m._ap_checkpoint_changes(result,root)
                    assert json.loads(changes['src/data/wild_encounters.json'])['wild_encounter_groups'][0]['encounters'][0]['land_mons']['mons'][1]['min_level']==4
                    return 'Three milestones auto-chain; delayed m2 receipt automatically resolves before m3; all effects checkpointed and live source untouched'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L120','long','3.0.7 Automatic milestone transition with delayed receipt and real encounters',l120)

            def l121():
                runtime=sys.modules['crucible_runtime']
                try:runtime.decode(json.dumps({'draft':{'title':'Mixed blueprint','blueprint_id':'ds_bp_123456789abc','operations':[{'op':'map.paint','params':{}}]}}))
                except ValueError as err:assert 'blueprint' in str(err).lower()
                else:raise AssertionError('Mixed blueprint operations silently lost')
                facts=m._ap_milestone_handoff([{'op':'mechanics.species_create','params':{'identifier':'OLYMPIAN'}},{'op':'map.generate','params':{'name':'Temple Hill','connection':{'target':'MAP_LITTLEROOT_TOWN','direction':'up'}}}])
                assert facts[0]['species_id']=='SPECIES_OLYMPIAN' and facts[1]['created_maps']==['MAP_MAZORA_TEMPLE_HILL'] and facts[1]['connection']['direction']=='up',facts
                return 'Mixed blueprint rejected instead of losing edits; generated species and map/connection identifiers carried forward'
            exec_task('L121','long','3.0.7 Blueprint integrity and milestone handoff',l121)

            def l122():
                # Actual 7-step chain, with real map creation and subsequent
                # modification. Long creator context must survive both gates.
                goal=('Create an original coastal chapter with coherent continuity. '+
                      'Preserve the creator’s story premise and all existing unrelated game systems. '*33+
                      ' The last milestone must retain this exact ending instruction.')[:2670]
                run=ap_new(goal,7,allow_web_search=True,allow_sprite_gen=True)
                orig=m.command_snapshot(root);requests=[];lengths={};seen=[]
                def fh(p,u,b):
                    prompt=next(x['content'] for x in b['messages'] if x['role']=='user')
                    assert isinstance(prompt,str),'Unexpected paid visual QA in default Autopilot'
                    mid=int(re.search(r'MILESTONE m(\d+):',prompt).group(1))
                    requests.append(mid);lengths[mid]=len(prompt.encode())
                    assert goal in prompt and len(prompt.encode())<=16000
                    if not seen or seen[-1]!=mid:seen.append(mid)
                    if mid==4:
                        if not any(x['role']=='tool' for x in b['messages']):
                            return tc_msg('dreamscape',{'mode':'blueprint','template':'MAP_LITTLEROOT_TOWN','name':'Temple Proof','biome':'mystic_grove','width':16,'height':14,'seed':99},'temple')
                        obs=json.loads(next(x['content'] for x in reversed(b['messages']) if x['role']=='tool'))['observation']['result']
                        return tc_msg('stage_draft',{'title':'Create temple','blueprint_id':obs['blueprint_id']},'temple_stage')
                    if mid==5:
                        assert 'MAP_MAZORA_TEMPLE_PROOF' in prompt and len(prompt)>6000,(len(prompt),prompt[-500:])
                        assert (m.ROOT/'data/maps/MazoraTempleProof/map.json').is_file()
                        op={'op':'adventure.event_create','params':{'id':'MAP_MAZORA_TEMPLE_PROOF','label':'Mazora_TempleProofSign','steps':[{'kind':'message','value':'Enter the temple.'}]}}
                    elif mid==7:
                        assert 'Mazora_TempleProofSign' in prompt
                        op={'op':'adventure.event_create','params':{'id':'MAP_MAZORA_TEMPLE_PROOF','label':'Mazora_TempleProofEnd','steps':[{'kind':'message','value':'Trial complete.'}]}}
                    else:
                        field={1:'baseHP',2:'baseAttack',3:'baseDefense',6:'baseSpeed'}[mid]
                        op={'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{field:70+mid}}}
                    ops=[op]
                    if mid==5:ops.insert(0,{'op':'map.paint','params':{'id':'MAP_MAZORA_TEMPLE_PROOF','cells':[{'x':4,'y':4,'tile':3,'collision':0}]}})
                    return tc_msg('stage_draft',{'title':f'Step {mid}','operations':ops},f'long{mid}')
                try:
                    with patch.object(m._CRUCIBLE_BRIDGE,'_soft_vision_call',side_effect=AssertionError('Default Autopilot must not make optional paid vision calls')):out=ap_fake(run,fh)
                    assert out['status']=='completed' and seen==list(range(1,8)),(out.get('error'),seen,out['events'][-10:])
                    assert len(out['checkpoints'])==7 and out['unknown_cost_calls']==0
                    assert 'data/layouts/MazoraTempleProof/map.bin' in out['milestones'][4]['changed_files'] and out['milestones'][4]['verification']['visual_qa_mode']=='local_only',out['milestones'][4]['verification']
                    assert len([e for e in out['events'] if e['kind']=='milestone_transition'])==6
                    delta=m._ap_checkpoint_changes(out,root)
                    assert b'Mazora_TempleProofEnd' in delta['data/maps/MazoraTempleProof/scripts.inc']
                    assert m.command_snapshot(root)==orig and m._ap_internal_prompt_limit()==6000
                    return f'7/7 milestones auto-chain with actual blueprint, later paint and two scripts, m5={lengths[5]} UTF-8 bytes; zero optional cloud QA; manual cap unchanged'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L122','long','3.0.8 Long chapter context, blueprint handoff and auto-transition',l122)

            def l123():
                # Simulate the transport's actual HTTPError, not an invented
                # billing receipt or an error message injected after syn_http.
                run=ap_new('Paint the town then change a stat',2,allow_cloud_vision_qa=True)
                original_http=m.syn_http;wire=[];primary=[];orig=m.command_snapshot(root)
                def deny(req,timeout=None):
                    wire.append(req.full_url)
                    return_error=urllib.error.HTTPError(req.full_url,429,'Too Many Requests',{'Retry-After':'14354','X-Request-ID':'req_denied_308'},io.BytesIO(json.dumps({'error':{'type':'rate_limit_error','code':'api_key_usd_limit','message':'Daily USD limit exceeded'}}).encode()))
                    raise return_error
                def fh(p,u,b):
                    if any(isinstance(x.get('content'),list) for x in b['messages']):
                        return original_http(p,u,b)
                    prompt=next(x['content'] for x in b['messages'] if x['role']=='user')
                    mid=1 if 'MILESTONE m1:' in prompt else 2;primary.append(mid)
                    op={'op':'map.paint','params':{'id':'MAP_OLDALE_TOWN','cells':[{'x':4+mid,'y':4,'tile':3,'collision':0}]}}
                    return tc_msg('stage_draft',{'title':'Paint town','operations':[op]},f'qa{mid}')
                try:
                    with patch.object(m,'syn_credentials',return_value=('https://fixture.invalid/api/v1','fixture')),patch.object(m.urllib.request,'build_opener') as opener,patch.object(m,'senses_route',return_value={'provider':'nano','model':'z-ai/glm-5.3:thinking'}),patch.object(m,'_nano_billing_lookup_once',side_effect=AssertionError('Preflight denial does not have a receipt')):
                        opener.return_value.open.side_effect=deny
                        out=ap_fake(run,fh)
                    assert out['status']=='completed' and primary==[1,2] and len(wire)==1,(out.get('error'),primary,wire,out['events'][-10:])
                    assert out['unknown_cost_calls']==0 and out['preflight_rejected_calls']==1
                    assert out['milestones'][0]['verification']['cloud_visual_status']=='unavailable' and out['milestones'][1]['verification']['visual_qa_mode']=='local_only'
                    with m.cortex_db() as db:
                        r=db.execute('SELECT c.outcome,c.usd_nano,r.code,r.retry_until,r.optional_vision FROM calls c JOIN provider_preflight_rejections r ON c.id=r.ticket WHERE c.purpose LIKE ?',('autopilot:'+run['id']+':%',)).fetchone()
                        assert r and r['outcome']=='vision_rate_limited' and r['usd_nano']==0 and r['code']=='api_key_usd_limit' and r['optional_vision']==1 and r['retry_until']-time.time()>14000,dict(r) if r else None
                        assert m.cortex_hold(db,'nano') is None
                    assert m.command_snapshot(root)==orig
                    return 'One actual-shaped 429 USD-limit rejection; no receipt lookup, no unknown cost, local fallback, next milestone completed with no second vision call'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L123','long','3.0.8 Optional vision 429 no-charge evidence and continuation',l123)

            def l124():
                run=ap_new('Test a denied required provider call')
                m._AU_LOCAL.autopilot_context=run;m._AU_LOCAL.autopilot_milestone='m1'
                try:
                    with patch.object(m,'cortex_limits',return_value={'daily_requests':500,'daily_usd':'50.00'}):
                        t=m.cortex_begin('nano','fixture')
                        assert m._cortex_record_preflight_rejection(t,429,'api_key_usd_limit',14354,'req_critical308')
                        # Simulate interruption BEFORE cortex_finish.
                        m._ap_sync_spend(run)
                        assert run['unknown_cost_calls']==0 and run['preflight_rejected_calls']==1
                        with m.cortex_db() as db:
                            assert m.cortex_hold(db,'nano')=='rate_limited'
                            row=db.execute('SELECT outcome,usd_nano FROM calls WHERE id=?',(t,)).fetchone();assert tuple(row)==('rate_limited',0)
                        with m.cortex_db(True) as db:
                            db.execute('UPDATE provider_preflight_rejections SET retry_until=? WHERE ticket=?',(time.time()-1,t));db.commit()
                        with m.cortex_db() as db:assert m.cortex_hold(db,'nano') is None
                        t2=m.cortex_begin('nano','fixture')
                        m._cortex_record_request_id(t2,'req_accepted308')
                        assert not m._cortex_record_preflight_rejection(t2,429,'api_key_usd_limit',14354,'req_accepted308')
                        assert not m._cortex_record_preflight_rejection(t2,429,'generic_rate_limit',45)
                        m.cortex_finish(t2,'transport_failed',{},0)
                        m._ap_sync_spend(run);assert run['unknown_cost_calls']==1
                        # Prevent this intentionally unresolved fixture call from
                        # polluting other test runs. No pretending its cost is zero.
                    return 'Required USD limit stays blocked for Retry-After; rejection survives crash; previously accepted or generic failure remains unknown'
                finally:
                    m._AU_LOCAL.autopilot_context=None;m._AU_LOCAL.autopilot_milestone=None;m._CORTEX_LOCAL.ap_ticket=None
                    m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L124','long','3.0.8 Atomic preflight accounting, real quota hold and ambiguity guard',l124)

            # Real-size secondary banks, not the original 256-slot blank fixture.
            def full_secondary_fixture(used_count,duplicate=False):
                import random
                rnd=random.Random(309)
                rel='data/tilesets/secondary/petalburg/'
                paths=[root/(rel+'tiles.png'),root/(rel+'metatiles.bin'),root/(rel+'metatile_attributes.bin'),root/'data/tilesets/primary/general/metatiles.bin']
                saved={p:p.read_bytes() for p in paths}
                tiles=[bytes(64)]+[bytes(rnd.randrange(1,16) for _ in range(64)) for _ in range(511)]
                if duplicate:
                    for t in range(180,250):tiles[t]=m._artwork1542_flip(tiles[t-150],1024)
                sheet=Image.new('P',(128,256));sheet.putpalette([0,0,0]+[120,180,120]*15+[0]*(768-48))
                for i,t in enumerate(tiles):
                    tile=Image.frombytes('P',(8,8),t);sheet.paste(tile,(i%16*8,i//16*8))
                sheet.save(paths[0],bits=4)
                vals=[(512+i)|(6<<12)|(1024 if i%2 else 0) for i in range(used_count)]
                vals.extend([512|(6<<12)]*((-len(vals))%8))
                paths[1].write_bytes(struct.pack('<'+'H'*len(vals),*vals))
                paths[2].write_bytes(struct.pack('<'+'H'*(len(vals)//8),*([0x1000]*(len(vals)//8))))
                # A shared primary metatile references a secondary index the
                # allocator must pin, even though no secondary meta uses it.
                pv=list(struct.unpack('<'+'H'*(len(saved[paths[3]])//2),saved[paths[3]]));pv[-1]=1023|(6<<12)
                paths[3].write_bytes(struct.pack('<'+'H'*len(pv),*pv))
                m.ms20_invalidate();m.Renderer.png_tiles.cache_clear();m.Renderer.tileset.cache_clear()
                return saved,tiles,vals
            def restore_secondary_fixture(saved):
                for p,raw in saved.items():p.write_bytes(raw)
                m.Renderer.png_tiles.cache_clear();m.Renderer.tileset.cache_clear();m.ms20_invalidate()
            def capacity_art(aid,w,h,seed):
                import random
                rng=random.Random(seed);im=Image.new('RGBA',(w,h));palette=[(240,232,218,255),(48,72,120,255),(110,88,53,255)]
                im.putdata([palette[rng.randrange(3)] for _ in range(w*h)])
                buf=io.BytesIO();im.save(buf,format='PNG')
                ed=m.eyestosee_dir();ed.mkdir(parents=True,exist_ok=True)
                (ed/(aid+'.json')).write_text(json.dumps({'id':aid,'profile_id':m.PROFILE_ID,'preset':'building'}))
                (ed/(aid+'_raw.png')).write_bytes(buf.getvalue())

            def l125():
                saved,tiles,old_refs=full_secondary_fixture(430,True)
                aids=['es_capacity309a','es_capacity309b']
                for aid,sz,seed in zip(aids,[(80,64),(48,48)],(1,2)):capacity_art(aid,*sz,seed)
                run=ap_new('Create temple then decorate with two original structures',2,allow_sprite_gen=True)
                before=m.command_snapshot(root);seen=[]
                def fh(p,u,b):
                    text=next(x['content'] for x in b['messages'] if x['role']=='user')
                    mid=1 if 'MILESTONE m1:' in text else 2
                    seen.append(mid)
                    tools=[x for x in b['messages'] if x['role']=='tool']
                    if mid==1:
                        if not tools:return tc_msg('dreamscape',{'mode':'blueprint','template':'MAP_OLDALE_TOWN','name':'Capacity Temple','biome':'mystic_grove','width':16,'height':14,'seed':39},'cp_bp')
                        obs=json.loads(tools[-1]['content'])['observation']['result']
                        return tc_msg('stage_draft',{'title':'Create temple','blueprint_id':obs['blueprint_id']},'cp_stage')
                    if not tools:return tc_msg('terrain',{'query':'MAP_MAZORA_CAPACITY_TEMPLE'},'capread')
                    obs=json.loads(tools[-1]['content'])['observation']['result']
                    cap=obs['artwork_capacity']
                    assert cap['secondary_tiles']==512 and cap['available_graphics_slots']>=140 and cap['reclaimable_graphics_slots']>=140,cap
                    return tc_msg('stage_draft',{'title':'Decorate temple','operations':[
                        {'op':'map.artwork_stage','params':{'id':'MAP_MAZORA_CAPACITY_TEMPLE','name':'CapacityHall','artifact_id':aids[0],'x':1,'y':5,'width_px':80,'height_px':64}},
                        {'op':'map.artwork_stage','params':{'id':'MAP_MAZORA_CAPACITY_TEMPLE','name':'CapacityShrine','artifact_id':aids[1],'x':8,'y':5,'width_px':48,'height_px':48}}]},'cp_art')
                try:
                    out=ap_fake(run,fh)
                    assert out['status']=='completed' and seen==[1,1,2,2],(out.get('error'),seen,out['events'][-12:])
                    changes=m._ap_checkpoint_changes(out,root)
                    folder='data/tilesets/secondary/mazora_capacityhall/'
                    sheet=Image.open(io.BytesIO(changes[folder+'tiles.png']))
                    assert sheet.size==(128,256)
                    new_tiles=[sheet.crop((x,y,x+8,y+8)).tobytes() for y in range(0,256,8) for x in range(0,128,8)]
                    new_refs=[v[0] for v in struct.iter_unpack('<H',changes[folder+'metatiles.bin'])]
                    # All inherited metatiles (including unused ones) retain each
                    # original indexed pixel, palette bits and metatile ID.
                    for old,new in zip(old_refs,new_refs):
                        assert old&0xF000==new&0xF000
                        assert m._artwork1542_flip(tiles[(old&1023)-512],old&0xC00)==m._artwork1542_flip(new_tiles[(new&1023)-512],new&0xC00)
                    assert new_tiles[511]==tiles[511],'Primary cross-bank ref changed'
                    assert m.command_snapshot(root)==before
                    assert out['milestones'][1]['verification']['status']=='passed'
                    return 'Full 512-slot inherited bank: exact duplicate/mirror/padding reuse; two custom artworks staged on new Dreamscape map in same milestone, all inherited pixel refs verified and live bytes unchanged'
                finally:
                    m.autopilot_dispatch({'action':'delete','id':run['id']})
                    for aid in aids:m.eyestosee_artifacts_dispatch({'action':'delete','id':aid})
                    restore_secondary_fixture(saved)
            exec_task('L125','long','3.0.9 Real-sized full secondary graphics bank + cumulative artwork',l125)

            def l126():
                saved,tiles,old_refs=full_secondary_fixture(507)
                aid='es_fits309';capacity_art(aid,80,64,5);turns=[]
                try:
                    baseline=m.command_snapshot(root)
                    cap=m.artwork1542_capacity({'id':'MAP_OLDALE_TOWN'})
                    assert cap['available_graphics_slots']==4,cap
                    def fh(p,u,b):
                        um=b['messages'][-1]['content']
                        if isinstance(um,list) and any(isinstance(x,dict) and x.get('type')=='image_url' for x in um):
                            return stop_msg(json.dumps({'verdict':'pass','summary':'Memorial fits the map.','issues':[]}),'fit_vision')
                        turns.append(1)
                        if len(turns)>1:
                            err=next(x['content'] for x in reversed(b['messages']) if x['role']=='tool')
                            assert 'Secondary graphics tile capacity exhausted' in err and 'same artifact' in err.lower(),err
                        sz=80 if len(turns)==1 else 16
                        return tc_msg('stage_draft',{'title':'Fit temple memorial','operations':[{'op':'map.artwork_stage','params':{'id':'MAP_OLDALE_TOWN','name':'FitTemple','artifact_id':aid,'x':0,'y':4,'width_px':sz,'height_px':64 if sz==80 else 16,'walkable_door':False}}]},'fit'+str(len(turns)))
                    res=run_agent('Place a custom temple memorial, use a smaller footprint if necessary.',fh)
                    assert res.get('crucible_status')=='review_ready' and len(turns)==2,(res.get('reason'),res.get('static_verification'),len(turns))
                    assert res['command']['operations'][0]['payload']['artifact_id']==aid
                    assert m.command_snapshot(root)==baseline
                    return 'True capacity bottleneck: 4 available graphics slots; large art rejected, same artifact re-staged 16x16 within original agent task after actionable feedback; no live writes'
                finally:
                    m.eyestosee_artifacts_dispatch({'action':'delete','id':aid});restore_secondary_fixture(saved)
            exec_task('L126','long','3.0.9 Real capacity exhaustion, same-artifact correction',l126)

            def l127():
                calls=[]
                def fh(p,u,b):
                    calls.append(1)
                    if len(calls)==1:return tc_msg('terrain',{'query':'MAP_OLDALE_TOWN'},'bad call id')
                    msg=next(x['content'] for x in b['messages'] if x['role']=='user')
                    assert 'host_format_correction' in msg and 'Invalid or reused native call ID' in msg,msg[-1000:]
                    return tc_msg('stage_draft',{'title':'Change HP','operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':91}}}]},'valid309')
                out=run_agent('Change Eevee HP to 91.',fh)
                assert out['crucible_status']=='review_ready' and len(calls)==2,(out.get('reason'),len(calls))
                return 'Invalid native call identifier rejected, bounded correction actually visible to provider on next request, valid draft passes; no relaxation of schema'
            exec_task('L127','long','3.0.9 Native response format correction reaches provider',l127)

            def l128():
                run=ap_new('Generate artwork for later stage',allow_sprite_gen=True)
                m._AU_LOCAL.autopilot_context=run;m._AU_LOCAL.autopilot_milestone='m1'
                im=Image.new('RGB',(128,128),(255,0,255));im.paste((40,160,180),(25,25,100,100))
                buf=io.BytesIO();im.save(buf,format='PNG');b64=base64.b64encode(buf.getvalue()).decode()
                requests=[];ids=[]
                def fh(p,u,b):
                    assert u=='/images/generations',u
                    requests.append(1)
                    return {'data':[{'b64_json':b64}],'usage':{'cost':0,'currency':'USD'}}
                args={'prompt':'An original coastal marble hall with a blue roof','preset':'building','model':'qwen-image','run_vision_qa':False}
                try:
                    with patch.object(m,'cortex_limits',return_value={'daily_requests':500,'daily_usd':'50.00'}),patch.object(m,'syn_http',side_effect=fh):
                        one=m.eyestosee_generate_sprite(args,allow_sprite_gen=True,cloud=True);ids.append(one['artifact_id'])
                        # Reopen the persisted run, as a subsequent milestone attempt would.
                        m._AU_LOCAL.autopilot_context=m.autopilot_load_run(run['id'])
                        two=m.eyestosee_generate_sprite(args,allow_sprite_gen=True,cloud=True)
                        assert two['artifact_id']==one['artifact_id'] and two['cost_usd']==0 and len(requests)==1
                        rows=m._ap_artifact_candidates(m._AU_LOCAL.autopilot_context,'m1')
                        assert any(x['artifact_id']==one['artifact_id'] for x in rows)
                        # A changed saved image must NOT be reused.
                        (m.eyestosee_dir()/(one['artifact_id']+'_preview.png')).write_bytes(b'tampered')
                        three=m.eyestosee_generate_sprite(args,allow_sprite_gen=True,cloud=True);ids.append(three['artifact_id'])
                        assert len(requests)==2 and three['artifact_id']!=one['artifact_id']
                        assert not m._ap_artifact_candidates(run,'m2')
                    return 'Exact art request across saved run retries uses one generation; changed artifact hash invalidates cache; milestones isolated'
                finally:
                    m._AU_LOCAL.autopilot_context=None;m._AU_LOCAL.autopilot_milestone=None
                    for aid in ids:m.eyestosee_artifacts_dispatch({'action':'delete','id':aid})
                    m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L128','long','3.0.9 Durable artifact reuse and integrity invalidation',l128)

            def l129():
                # All six checkpoints survive a stopped final step; actual map
                # creation, exact guide script repair, NPC gfx repair, and a
                # receipt-confirmed broken decision in the SAME final task.
                goal='Create an original coastal chapter ending in a temple trial.'
                ms=[{'id':f'm{i}','title':f'Step {i}','description':('Create Trial Temple then settle later events' if i==4 else 'Edit guide script and add a trial NPC on MAP_MAZORA_TRIAL_TEMPLE' if i==7 else f'Prepare chapter step {i}'),'depends':[f'm{i-1}'] if i>1 else []} for i in range(1,8)]
                run=m.autopilot_create_run({'confirm':True,'goal':goal,'max_usd':1,'milestones':ms})
                baseline=m.command_snapshot(root);calls=[];final_turn=[0];lookups=[]
                mid='MAP_MAZORA_TRIAL_TEMPLE';lbl='Mazora_TrialTemple_Guide'
                def fh(p,u,b):
                    msg=next(x['content'] for x in b['messages'] if x['role']=='user')
                    mi=int(re.search(r'MILESTONE m(\d+):',msg).group(1))
                    calls.append(mi)
                    assert b['stream'] is False,'Autopilot should use complete non-stream decisions by default'
                    tools=[x for x in b['messages'] if x['role']=='tool']
                    if mi==4:
                        if not tools:return tc_msg('dreamscape',{'mode':'blueprint','template':'MAP_LITTLEROOT_TOWN','name':'Trial Temple','biome':'mystic_grove','width':16,'height':14,'seed':99,'add_guide_npc':True},'trial_bp')
                        obs=json.loads(tools[-1]['content'])['observation']['result']
                        return tc_msg('stage_draft',{'title':'Create trial temple','blueprint_id':obs['blueprint_id']},'trial_map')
                    if mi!=7:
                        field={1:'baseHP',2:'baseAttack',3:'baseDefense',5:'baseSpeed',6:'baseSpAttack'}[mi]
                        return tc_msg('stage_draft',{'title':f'Prepare {mi}','operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{field:75+mi}}}]},f'trial_{mi}')
                    final_turn[0]+=1;t=final_turn[0]
                    assert lbl in msg and 'exact_script_excerpts' in msg,msg[-1800:]
                    # Inject actual errors in the same planner task.
                    if t==2:
                        err=json.loads(tools[-1]['content'])['observation']['result']
                        assert 'graphics_id' in err['error'] and any('OBJ_EVENT_GFX_BOY_2' in x.get('existing_overworld_ids',[]) for x in err['source_grounded_correction']),err
                    if t==3:
                        err=json.loads(tools[-1]['content'])['observation']['result']
                        assert 'matched 0 times' in err['error'] and any(x['label']==lbl and x['blocks'][0]['raw_text'] for x in err['source_grounded_correction']),err
                        m._cortex_record_request_id(m._CORTEX_LOCAL.ap_ticket,'req_trial_interrupted')
                        return {'choices':[{'message':{'content':'partial invalid draft'},'finish_reason':'error'}],'_mn93_incomplete':True,'usage':{}}
                    if t==4:
                        assert 'host_format_correction' in msg and 'confirmed zero' in msg
                        assert len(tools)>=2 # original source correction observations retained
                    # Stable new NPC coords from actual map; do not collide with guide.
                    a=m.adventure({'id':mid})
                    ev=a['map']['object_events'];v=m.studio_map_view({'id':mid})
                    occ={(e['x'],e['y']) for e in v['events']}
                    xy=next((x,y) for y in range(2,v['height']-2) for x in range(2,v['width']-2) if (x,y) not in occ and ((v['cells'][y*v['width']+x]>>10)&3)==0)
                    old='imaginary text that does not exist' if t in (1,2) else 'release\nend'
                    ops=[{'op':'adventure.script_patch','params':{'id':mid,'patches':[{'label':lbl,'old_text':old,'new_text':'\trelease\n\tend'}]}},
                         {'op':'adventure.event_create','params':{'id':mid,'label':'TrialGate','steps':[{'kind':'message','value':'The trial awaits.'}]}},
                         {'op':'map.event_patch','params':{'id':mid,'kind':'object_events','values':{'x':xy[0],'y':xy[1],'script':'TrialGate','graphics_id':'SPECIES_EEVEE' if t==1 else 'boy 2'}}}]
                    # Genuine source change, not a no-op, to verify guide script staging.
                    if t>=4:ops[0]['params']['patches'][0]['new_text']='\tsetflag FLAG_UNUSED_0x020\n\trelease\n\tend'
                    return tc_msg('stage_draft',{'title':'Temple trial','operations':ops},'trial_final'+str(t))
                def lookup(rid):
                    lookups.append(rid);return (0,None)
                try:
                    with patch.object(m,'_nano_billing_lookup_once',side_effect=lookup):
                        for _ in range(6):
                            held=ap_fake(run,fh,single_step=True)
                            assert held['status']=='paused',(held.get('error'),held['events'][-6:])
                        assert len(m.autopilot_load_run(run['id'])['checkpoints'])==6
                        out=ap_fake(run,fh)
                    assert out['status']=='completed' and len(out['checkpoints'])==7,(out.get('error'),calls,final_turn,out['events'][-12:])
                    assert final_turn[0]==4 and calls.count(4)==2 and calls.count(7)==4, calls
                    assert lookups==['req_trial_interrupted'] and out['unknown_cost_calls']==0,lookups
                    assert out['milestones'][6]['attempts']==1 and sum(e['kind']=='decision_recovery' for e in out['events'])==1
                    delta=m._ap_checkpoint_changes(out,root)
                    sc=delta['data/maps/MazoraTrialTemple/scripts.inc']
                    assert b'setflag FLAG_UNUSED_0x020' in sc and b'Mazora_TrialGate' in sc
                    assert any(e['script']=='Mazora_TrialGate' and e['graphics_id']=='OBJ_EVENT_GFX_BOY_2' for e in json.loads(delta['data/maps/MazoraTrialTemple/map.json'])['object_events'])
                    assert m.command_snapshot(root)==baseline
                    prior_plan=m.COMMAND_PLAN
                    try:
                        sf=m.autopilot_stage_final(run['id'])
                        assert sf['ok'] and set(m.COMMAND_PLAN['changes'])==set(delta)
                        assert m.command_snapshot(root)==baseline
                    finally:m.COMMAND_PLAN=prior_plan
                    return 'Six durable checkpoints reopened; final NPC and script failures repaired with actual source; confirmed-zero interruption recovered in same task; 7/7 milestones and final Command Studio preview; live source unchanged'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L129','long','3.0.10 Final milestone source-grounded recovery + completed checkpoint chain',l129)

            def l130():
                source='Guide::\n\tlock\n\tmsgbox Text, MSGBOX_DEFAULT\n\trelease\n\tend\n\nText:\n\t.string "Welcome home!$"\n'
                assert m.script_patch_resolve_anchor(source,'Guide','3:     msgbox Text, MSGBOX_DEFAULT\n4: release')=='\tmsgbox Text, MSGBOX_DEFAULT\n\trelease'
                assert m.script_patch_resolve_anchor(source,'Guide','msgbox Wrong, MSGBOX_DEFAULT')=='msgbox Wrong, MSGBOX_DEFAULT'
                assert m.script_patch_resolve_anchor(source,'Guide','Welcome home!')=='Welcome home!'
                dup='Guide::\n\tlock\n\tlock\n\tend\n'
                assert m.script_patch_resolve_anchor(dup,'Guide','  lock')=='  lock'
                assert m.event_graphics_resolve('boy 2')=='OBJ_EVENT_GFX_BOY_2'
                try:m.event_graphics_resolve('SPECIES_EEVEE')
                except ValueError:pass
                else:raise AssertionError('Species ID silently substituted for overworld graphic')
                return 'Unique numbered/indentation anchor canonicalized; ambiguous and invented content not repaired; exact NPC abbreviation only'
            exec_task('L130','long','3.0.10 Exact-only source and graphics canonicalization guards',l130)

            def l131():
                # Missing receipt and positive charge are never grounds for a
                # new inference. No second provider call or live writes.
                notes=[]
                for cost in (None,'0','0.02'):
                    run=ap_new('Raise Eevee HP only')
                    prev=m.command_snapshot(root);calls=[]
                    def fh(p,u,b):
                        calls.append(1)
                        usage={} if cost is None else {'cost':cost,'currency':'USD'}
                        return {'choices':[{'message':{'content':'incomplete'},'finish_reason':'error'}],'_mn93_incomplete':True,'usage':usage}
                    try:
                        out=ap_fake(run,fh)
                        assert len(calls)==1 and out['status']=='paused' and out['milestones'][0]['status']=='pending',(cost,out,calls)
                        assert out['unknown_cost_calls']==(1 if cost in (None,'0') else 0)
                        assert not any(e['kind']=='decision_recovery' for e in out['events'])
                        assert m.command_snapshot(root)==prev
                        notes.append(cost)
                    finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
                return 'Unknown, unconfirmed zero, and positive charges pause; no retry or partial execution'
            exec_task('L131','long','3.0.10 Incomplete response without zero charge remains blocked',l131)

            def l132():
                # New identifier is malformed, not an existing target. Exact
                # bindings work even if append is before scene creation.
                run=ap_new('Add a new temple guard NPC to Littleroot')
                orig=m.command_snapshot(root);calls=[]
                raw='Temple Guard 132::';canonical='Mazora_Temple_Guard_132'
                def fh(p,u,b):
                    calls.append(1)
                    assert b['max_tokens']==32768
                    return tc_msg('stage_draft',{'title':'Temple guard','operations':[
                        {'op':'map.event_patch','params':{'id':'MAP_LITTLEROOT_TOWN','kind':'object_events','x':4,'y':3,'graphics_id':'boy 2','script':'Temple Guard 132'}},
                        {'op':'adventure.event_create','params':{'id':'MAP_LITTLEROOT_TOWN','label':raw,'steps':[{'kind':'message','value':'Welcome to the trial.'}]}}
                    ]},'newlabel132')
                try:
                    out=ap_fake(run,fh)
                    assert out['status']=='completed' and len(calls)==1,(out.get('error'),out['events'][-8:],calls)
                    changes=m._ap_checkpoint_changes(out,root)
                    assert (canonical+'::').encode() in changes['data/maps/LittlerootTown/scripts.inc']
                    assert any(e['script']==canonical for e in json.loads(changes['data/maps/LittlerootTown/map.json'])['object_events'])
                    assert m.command_snapshot(root)==orig
                    return 'Malformed new label and earlier flat NPC binding corrected atomically in a single decision; live ROM unchanged'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L132','long','3.0.11 Screenshot label repair with binding dependency',l132)

            def l133():
                from crucible_contracts import normalize_new_script_labels as normalize
                def op(label):return {'op':'adventure.event_create','params':{'id':'MAP_LITTLEROOT_TOWN','label':label,'steps':[{'kind':'message','value':'Hello'}]}}
                existing=next(iter(m.story154_blocks(m.adventure({'id':'MAP_LITTLEROOT_TOWN'})['script'])))
                cases=[
                    [op(existing+'::')],
                    [op('NewLabel133'),op('Mazora_NewLabel133')],
                    [op('NewLabel133'),{'op':'map.event_patch','params':{'id':'MAP_ROUTE101','kind':'object_events','values':{'script':'NewLabel133'}}}],
                    [op('NewLabel133'),{'op':'adventure.script_patch','params':{'id':'MAP_LITTLEROOT_TOWN','patches':[{'label':existing,'old_text':'release','new_text':'goto NewLabel133'}]}}]
                ]
                for ops in cases:
                    try:normalize(m,{'operations':ops},lambda refs:None)
                    except ValueError:pass
                    else:raise AssertionError(('Unsafe new name repair accepted',ops))
                raw='mazora_'+('LongTempleTrialName'*5)
                d=normalize(m,{'operations':[op(raw)]},lambda refs:None)
                name=d['operations'][0]['params']['label']
                assert re.fullmatch(r'Mazora_[A-Za-z0-9_]{1,72}',name)
                assert normalize(m,{'operations':[op(raw)]},lambda refs:None)==d
                assert normalize(m,{'operations':[op('Mazora_Valid133')]},lambda refs:None)['operations'][0]['params']['label']=='Mazora_Valid133'
                return 'Existing labels, canonical collisions, cross-map and raw script references rejected; long generated name stable'
            exec_task('L133','long','3.0.11 Existing-script collision and renaming safety',l133)

            def l134():
                run=ap_new('Inspect Eevee then update its HP',defer_billing_receipts=True)
                calls=[];rid='req_deferred134';orig=m.command_snapshot(root)
                def fh(p,u,b):
                    calls.append(1)
                    if len(calls)==1:
                        m._cortex_record_request_id(m._CORTEX_LOCAL.ap_ticket,rid)
                        res=tc_msg('species',{'query':'Eevee'},'defer134')
                        res['usage'].pop('cost');res['usage'].pop('currency')
                        return res
                    ap=m._AU_LOCAL.autopilot_context
                    assert ap['unknown_cost_calls']==1 and ap['deferred_billing_calls']==1 and ap['reserved_billing_usd']==.05,ap
                    return tc_msg('stage_draft',{'title':'HP','operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':74}}}]},'stage134')
                try:
                    with patch.object(m,'_nano_billing_lookup_once',return_value=(None,31)) as lookup:
                        result=ap_fake(run,fh,priced=True)
                    assert len(calls)==2 and result['status']=='completed' and result['unknown_cost_calls']==1,(result.get('error'),calls,result['events'][-10:])
                    assert any(e['kind']=='billing_deferred' for e in result['events'])
                    assert m.command_snapshot(root)==orig
                    # A real receipt replaces the reserve, not adds it twice.
                    with m.cortex_db(True) as db:
                        db.execute('UPDATE billing_receipts SET next_lookup=0 WHERE request_id=?',(rid,));db.commit()
                    with patch.object(m,'_nano_billing_lookup_once',return_value=(12_000_000,None)):
                        m._ap_refresh_billing(result)
                    assert result['unknown_cost_calls']==0 and result['reserved_billing_usd']==0 and abs(result['total_cost_usd']-.012)<1e-9
                    return 'Opt-in successful inspection with a delayed receipt continued in the same context, reserve replaced by exact receipt; no replay'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L134','long','3.0.11 Reserved successful receipt, forward progress, exact settlement',l134)

            def l135():
                # Directly exercise the ledger eligibility cases without
                # spending 40 seconds waiting for an intentionally absent receipt.
                old=getattr(m._AU_LOCAL,'autopilot_context',None);oldmid=getattr(m._AU_LOCAL,'autopilot_milestone',None)
                priced={'rows':[{'id':'fixture','input_usd_m':'2','output_usd_m':'4'}]}
                for variant in ('interrupted','missing_price','no_progress','two_unknown','expired','cap','strict'):
                    run=ap_new('Prepare trial',defer_billing_receipts=variant!='strict',max_usd=.05 if variant=='cap' else 1)
                    try:
                        m._AU_LOCAL.autopilot_context=run;m._AU_LOCAL.autopilot_milestone='m1'
                        with m.cortex_db(True) as db:
                            for i in range(2 if variant=='two_unknown' else 1):
                                ticket=uuid.uuid4().hex
                                now=time.time()
                                db.execute('INSERT INTO calls(id,job,day,provider,model,started,finished,outcome,prompt_tokens,completion_tokens,purpose) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(ticket,'fixture',m.cortex_day(),'nano','fixture',now-10,now-400 if variant=='expired' else now,'invalid_response' if variant=='interrupted' else 'success',200,40,'autopilot:'+run['id']+':m1'))
                                db.execute('INSERT INTO billing_receipts VALUES(?,?,?,?,?)',(ticket,'req_'+ticket,now+3600,'pending','header'))
                                if variant!='no_progress':run.setdefault('billing_progress_tickets',[]).append(ticket)
                            db.commit()
                        with patch.object(m,'prism_snapshot',return_value={} if variant=='missing_price' else priced):
                            m._ap_sync_spend(run)
                            if variant=='cap':
                                assert run['reserved_billing_usd']==.05 and m._ap_budget_spend(run)>=run['config']['max_usd']
                                try:m._ap_provider_guard(run)
                                except m.CortexBudgetError as e:assert 'spending cap' in str(e).lower()
                                else:raise AssertionError('Reserve bypassed cap')
                            else:
                                assert m._ap_billing_blocked(run) and run['reserved_billing_usd']==0, (variant,run)
                    finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
                m._AU_LOCAL.autopilot_context=old;m._AU_LOCAL.autopilot_milestone=oldmid
                return 'Interrupted, unpriced, unproductive, multiple, expired, strict, and over-budget receipts remain blocked'
            exec_task('L135','long','3.0.11 Delayed receipt policy fails closed',l135)

            def l136():
                run=ap_new('Adjust Eevee HP')
                calls=[];orig=m.command_snapshot(root)
                def fh(p,u,b):
                    calls.append(1)
                    if len(calls)==1:
                        m._cortex_record_request_id(m._CORTEX_LOCAL.ap_ticket,'req_timeout136')
                        raise OSError('Cloud provider timeout; request charge may be unknown. No automatic retry.')
                    return tc_msg('stage_draft',{'title':'HP','operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':76}}}]},'timeout136b')
                try:
                    with patch.object(m,'_nano_billing_lookup_once',return_value=(0,None)) as lk:
                        out=ap_fake(run,fh)
                    assert out['status']=='completed' and len(calls)==2 and lk.call_count==1,(out.get('error'),calls,out['events'][-12:])
                    assert m.command_snapshot(root)==orig
                    return 'Exact confirmed zero receipt permits one fresh decision after real timeout classification, not a blind repeat'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L136','long','3.0.11 Receipt-confirmed transport timeout recovery',l136)

            def l137():
                run=ap_new('Adjust Eevee HP')
                calls=[]
                def fh(p,u,b):
                    calls.append(1)
                    return tc_msg('stage_draft',{'title':'Attempt '+str(len(calls)),'operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':999}}}]},'repeat137'+str(len(calls)))
                try:
                    out=ap_fake(run,fh)
                    assert out['status']=='paused' and len(calls)==2 and 'Identical rejected draft repeated' in out['error'],(out.get('error'),calls)
                    return 'Identical failed operation repeated only once; no third decision or paid outer restart'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L137','long','3.0.11 Identical draft failure circuit breaker',l137)

            def l138():
                run=ap_new('Adjust Eevee HP')
                calls=[]
                def fh(p,u,b):
                    calls.append(b['max_tokens'])
                    if len(calls)==1:
                        m._cortex_record_request_id(m._CORTEX_LOCAL.ap_ticket,'req_length138')
                        return {'choices':[{'message':{'content':'partial'},'finish_reason':'length'}],'usage':{}}
                    return tc_msg('stage_draft',{'title':'HP','operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':77}}}]},'length138b')
                try:
                    with patch.object(m,'_nano_billing_lookup_once',return_value=(0,None)),patch.dict(os.environ,{'STUDIO_AP_DECISION_TOKENS':'16384'}):
                        out=ap_fake(run,fh)
                    assert out['status']=='completed' and len(calls)==2 and all(n<=16384 for n in calls),(calls,out.get('error'))
                    return 'Token-limited decision discarded; receipt-verified zero permits exactly one continuation within explicit response ceiling'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L138','long','3.0.11 Token limit recovery respects explicit ceiling',l138)






            def l139():
                # Test provider wire request (not merely the saved UI value).
                results=[]
                for requested in (None,8192,32000,4096):
                    run=ap_new('Adjust Eevee HP',**({} if requested is None else {'decision_tokens':requested}))
                    calls=[]
                    def fh(p,u,b):
                        calls.append(b['max_tokens'])
                        return tc_msg('stage_draft',{'title':'HP','operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':79}}}]},'cap139')
                    try:
                        out=ap_fake(run,fh)
                        assert out['status']=='completed' and calls==[requested or 32768],(requested,calls,out.get('error'))
                        results.append(calls[0])
                    finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
                return 'Actual wire caps: '+str(results)+'; no automatic expansion beyond explicit selection'
            exec_task('L139','long','3.0.12 Configurable decision ceiling at provider boundary',l139)

            def l140():
                run=ap_new('Prepare trial')
                try:
                    assert run['config']['decision_tokens']==32768
                    run['config'].pop('decision_tokens')
                    m.autopilot_save_run(run)
                    restored=m.autopilot_load_run(run['id'])
                    assert restored['config']['decision_tokens']==32768
                    with patch.dict(os.environ,{'STUDIO_AP_DECISION_TOKENS':'12000'}):
                        assert m._ap_decision_ceiling(restored['config'])==12000
                        assert m._ap_decision_ceiling({'decision_tokens':4096})==4096
                    for value in (True,False,0,-1,None,32769,4095,32768.0,'32768',[],{}):
                        try:m._ap_validate_decision_tokens(value)
                        except ValueError:pass
                        else:raise AssertionError(('Invalid decision cap accepted',value))
                    return 'Legacy migration, strict numeric types, user selected cap and operator hard cap'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L140','long','3.0.12 Old checkpoints and invalid cap values',l140)

            def l141():
                # Force the cap through actual model catalog and context limit.
                calls=[]
                run=ap_new('Adjust Eevee HP')
                fake= {'rows':[{'id':'fixture','context':10000,'max_output':5000,'reasoning':True,'structured_output':True}]}
                old=getattr(m._AU_LOCAL,'autopilot_context',None)
                try:
                    m._AU_LOCAL.autopilot_context=run
                    with patch.object(m,'prism_snapshot',return_value=fake),patch.object(m,'au_context_limit',return_value=10000),patch.object(m,'au_task_guard',return_value=None),patch.object(m,'cortex_begin',return_value='fixture'),patch.object(m,'cortex_finish'),patch.object(m,'syn_http',side_effect=lambda p,u,b:(calls.append(b['max_tokens']) or stop_msg('{"answer":"ok"}','c141'))):
                        m.syn_call('nano','fixture',[{'role':'user','content':'x'*8000}],mode='deep',structured=True)
                    assert calls==[1488],calls
                    return '32768 configured ceiling still reduced to provider context remainder (1488)'
                finally:
                    m._AU_LOCAL.autopilot_context=old
                    m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L141','long','3.0.12 Advertised model/context hard limits',l141)

            def l142():
                from crucible_registry import validate, string
                schema=string(r'^[A-Za-z_]\w*$')
                for bad in ('Test\n','Test\r','Tést','Test\u200b','test😀'):
                    try:validate(bad,schema)
                    except ValueError:pass
                    else:raise AssertionError(('Invalid engine symbol accepted',bad))
                for valid in ('Mazora_Temple_42','LOCALID_PLAYER','FLAG_UNUSED_0x021'):
                    validate(valid,schema)
                schema=string(r'^[A-Za-z ]{1,30}(?:\n[A-Za-z ]{1,30})?$')
                validate('Hello\nWorld',schema)
                for bad in ('Hello\n','Hello\nWorld\n'):
                    try:validate(bad,schema)
                    except ValueError:pass
                    else:raise AssertionError(('Invalid trailing message newline accepted',bad))
                return 'Unicode lookalikes and hidden/trailing newlines rejected; valid two-line dialogue accepted'
            exec_task('L142','long','3.0.12 Invisible Unicode and newline contract attacks',l142)

            def l143():
                run=ap_new('Add a temple keeper')
                calls=[];before=m.command_snapshot(root)
                def fh(p,u,b):
                    calls.append(1)
                    return tc_msg('stage_draft',{'title':'Keeper','operations':[
                        {'op':'map.event_patch','params':{'id':'map_littleroot_town','kind':'object_events','x':4,'y':3,'graphics_id':'boy 2','script':'Temple Keeper 143'}},
                        {'op':'adventure.event_create','params':{'id':'LittlerootTown','label':'Temple Keeper 143:','steps':[{'kind':'message','value':'Welcome to the temple.'}]}}
                    ]},'alias143')
                try:
                    out=ap_fake(run,fh)
                    assert out['status']=='completed' and len(calls)==1,(calls,out.get('error'),out['events'][-6:])
                    delta=m._ap_checkpoint_changes(out,root)
                    assert any(o['script']=='Mazora_Temple_Keeper_143' for o in json.loads(delta['data/maps/LittlerootTown/map.json'])['object_events'])
                    assert m.command_snapshot(root)==before
                    return 'Different exact map spellings plus flat event and malformed label resolve to the same canonical NPC script in one decision'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L143','long','3.0.12 Combined map aliases and script dependency repair',l143)

            def l144():
                from crucible_contracts import normalize_new_script_labels as norm
                p=root/'data'/'global_trial144.s'
                p.write_text('\tMazora_TempleTrial144::\n\tend\n')
                def create(label):
                    return {'op':'adventure.event_create','params':{'id':'MAP_LITTLEROOT_TOWN','label':label,'steps':[{'kind':'message','value':'Hello'}]}}
                try:
                    for label in ('TempleTrial144','Mazora_TempleTrial144'):
                        try:norm(m,{'operations':[create(label)]},lambda _:None)
                        except ValueError as e:assert 'already exists' in str(e),e
                        else:raise AssertionError('Global assembly collision accepted')
                    draft={'operations':[create('Keeper144'),{'op':'adventure.atlas_assert','params':{'id':'MAP_LITTLEROOT_TOWN','expect':{'labels':['Keeper144']}}},{'op':'adventure.simulation_assert','params':{'id':'MAP_LITTLEROOT_TOWN','label':'Keeper144','expect':{'flags':[]}}}]}
                    normalized=norm(m,draft,lambda _:None)
                    assert normalized['operations'][1]['params']['expect']['labels']==['Mazora_Keeper144']
                    assert normalized['operations'][2]['params']['label']=='Mazora_Keeper144'
                    assert draft['operations'][0]['params']['label']=='Keeper144'
                    return 'Canonical and repaired names collide with indented .s symbols; typed verification references follow the new declaration'
                finally:p.unlink()
            exec_task('L144','long','3.0.12 Global assembler namespace and verification aliases',l144)

            def l145():
                from crucible_contracts import normalize_new_script_labels as norm
                from crucible_bridge import audit_objectives
                ops=[{'op':'adventure.event_create','params':{'id':'MAP_LITTLEROOT_TOWN','label':'New145','steps':[{'kind':'message','value':'Hello'}]}},{'op':'map.event_patch','params':{'id':'map_littleroot_town','kind':'object_events','x':4,'y':3,'script':'New145','graphics_id':'OBJ_EVENT_GFX_BOY_2'}}]
                rows=[{'stage_id':'a','title':'Create','depends_on':[],'operations':[ops[0]]},{'stage_id':'b','title':'Bind','depends_on':[],'operations':[ops[1]]}]
                d=norm(m,{'stages':rows},lambda _:None)
                _,errs=audit_objectives(m,d['stages'])
                assert any('explicit objective dependency' in e for e in errs),errs
                d['stages'][1]['depends_on']=['a']
                _,errs=audit_objectives(m,d['stages'])
                assert not errs,errs
                # Flat/nested disagreement must not be silently overwritten.
                ops[1]['params']['values']={'script':'Different'}
                try:norm(m,{'operations':ops},lambda _:None)
                except ValueError as e:assert 'conflicting flat and nested' in str(e)
                else:raise AssertionError('Conflicting script fields accepted')
                return 'Flat event fields and map spelling cannot evade grouped dependency validation; conflicting values rejected'
            exec_task('L145','long','3.0.12 Grouped dependency and conflicting field attacks',l145)

            def l146():
                one={'id':'m1','description':'Make a guide'}
                many=[{'id':'m2','description':'a'*950+' Keep the hidden exit.', 'depends_on':[' m1 ','m1']},one]
                out=m._ap_normalize_milestones(many)
                assert [r['id'] for r in out]==['m1','m2'] and out[1]['depends']==['m1'] and out[1]['description'].endswith('Keep the hidden exit.')
                cases=[[dict(one,depends='m2')],[dict(one,depends=[True])],[dict(one,depends=[''])],[dict(one,depends=['m1'])],[dict(one,depends=['m2'])],[dict(one,depends=[],depends_on=['m2'])],[dict(one,id=1)],[dict(one,description=['bad'])],[dict(one,description='x'*3201)],[one,one],[]]
                for rows in cases:
                    try:m._ap_normalize_milestones(rows)
                    except ValueError:pass
                    else:raise AssertionError(('Malformed plan accepted',rows))
                # Quick Plan should not discard objective seven and later.
                goal='; '.join('Create original scene number '+str(i) for i in range(1,9))
                quick=m.autopilot_plan_goal({'goal':goal})
                assert len(quick['milestones'])==8 and 'number 8' in quick['milestones'][-1]['description']
                return '11 malformed DAGs rejected; explicit dependency alias, full description and 8 objectives preserved'
            exec_task('L146','long','3.0.12 Architect DAG fuzz and lost requirements',l146)

            def l147():
                valid={'chapter_title':'Trial','design_notes':'Original art','milestones':[{'id':'m'+str(i),'description':'Task '+str(i),'depends':['m'+str(i-1)] if i>1 else []} for i in range(1,5)]}
                code=json.dumps(valid)
                assert m._ap_extract_json_obj(code)==valid
                assert m._ap_extract_json_obj('\x60\x60\x60json\n'+code+'\n\x60\x60\x60')==valid
                for raw in ('prefix '+code,code+' trailing',code+code,'{"milestones":[],"milestones":[1]}','{"x":NaN}','{"x":Infinity}','[{}]'):
                    assert m._ap_extract_json_obj(raw) is None,raw
                bad={**valid,'milestones':[dict(valid['milestones'][0],depends='m2')]+valid['milestones'][1:]}
                with patch.object(m,'syn_ready',return_value=True),patch.object(m,'syn_config',return_value={'provider':'nano','model':'fixture'}),patch.object(m,'syn_call',return_value={'content':json.dumps(bad)}) as call:
                    plan=m.autopilot_architect_chapter({'goal':'Original guardian trial','allow_web_search':False})
                assert call.call_count==1 and plan['source']=='chapter_architect_deterministic' and 'not a valid complete chapter DAG' in plan['design_notes'],plan
                return 'Ambiguous/malformed AI output never becomes an executable chapter; labeled fallback without repeated AI planning'
            exec_task('L147','long','3.0.12 Strict AI Chapter Architect response boundary',l147)

            def l148():
                assert m._exact_anchor_count('aaaa','aaa')==2
                assert m._exact_anchor_count('aaaa','aaaa')==1
                assert m._exact_anchor_count('aaaa','b')==0
                try:m.source_patch_apply_text('data/fixture.txt','aaaa',{'mode':'edit','patches':[{'old_text':'aaa','new_text':'b'}]})
                except ValueError as e:assert 'matched 2 times' in str(e),e
                else:raise AssertionError('Overlapping substring falsely treated as unique')
                new,count=m.source_patch_apply_text('data/fixture.txt','aaaa',{'mode':'edit','patches':[{'old_text':'aaaa','new_text':'b'}]})
                assert new=='b' and count==1
                return 'Overlapping text matches are ambiguous even where Python str.count returns 1; unique match still works'
            exec_task('L148','long','3.0.12 Exact source patch overlap trap',l148)

            def l149():
                run=ap_new('Create a keeper and its separate greeting')
                before=m.command_snapshot(root)
                turns=[]
                def fh(p,u,b):
                    turns.append(1)
                    if len(turns)==1:
                        # First generated script has an automatic _Text0 child.
                        ops=[{'op':'adventure.event_create','params':{'id':'MAP_LITTLEROOT_TOWN','label':'Mazora_Keeper149','steps':[{'kind':'message','value':'Hello'}]}},{'op':'adventure.event_create','params':{'id':'MAP_LITTLEROOT_TOWN','label':'Mazora_Keeper149_Text0','steps':[{'kind':'message','value':'Welcome'}]}}]
                    else:
                        ops=[{'op':'adventure.event_create','params':{'id':'MAP_LITTLEROOT_TOWN','label':'Mazora_Keeper149','binding':{'kind':'object_events','index':0},'steps':[{'kind':'message','value':'Hello'}]}}]
                    return tc_msg('stage_draft',{'title':'Keeper','operations':ops},'collision149'+str(len(turns)))
                try:
                    out=ap_fake(run,fh)
                    assert out['status']=='completed' and len(turns)==2,(out.get('error'),out['events'][-8:],turns)
                    assert m.command_snapshot(root)==before
                    return 'Generated child-label collision detected, one corrected decision completes in isolated sandbox'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L149','long','3.0.12 Hidden compiler-generated label collision',l149)

            def l150():
                run=ap_new('Add one new guard dialogue')
                before=m.command_snapshot(root);calls=[]
                def fh(p,u,b):
                    calls.append(1)
                    op={'op':'adventure.event_create','params':{'id':'MAP_LITTLEROOT_TOWN','label':'Mazora_NewGuard150','binding':{'kind':'object_events','index':0},'steps':[{'kind':'message','value':'Hello'}]}}
                    ops=[op]
                    if len(calls)==1:
                        ops.append({'op':'map.event_patch','params':{'id':'MAP_LITTLEROOT_TOWN','kind':'object_events','index':0,'values':{'script':'Mazora_NewGuard150'}}})
                    return tc_msg('stage_draft',{'title':'Guard','operations':ops},'bind150'+str(len(calls)))
                try:
                    out=ap_fake(run,fh)
                    assert out['status']=='completed' and len(calls)==2,(out.get('error'),out['events'][-8:],calls)
                    assert m.command_snapshot(root)==before
                    return 'Competing scene binding and direct event-patch writes rejected before applying; corrected single writer passes'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L150','long','3.0.12 Cross-operation binding conflict recovery',l150)

            def l151():
                # Reproduce the pre-merge approval leak: safe and unsafe paint
                # grouped on one map used to OR the safe confirm_events flag.
                run=ap_new('Paint a path and a solid monument near the village')
                before=m.command_snapshot(root);turns=[]
                def fh(p,u,b):
                    turns.append(1)
                    ops=[{'op':'map.paint','params':{'id':'MAP_LITTLEROOT_TOWN','cells':[{'x':3,'y':2,'tile':2,'collision':0}]}},{'op':'map.paint','params':{'id':'MAP_LITTLEROOT_TOWN','cells':[{'x':5 if len(turns)==1 else 2,'y':2,'tile':3,'collision':1}]}}]
                    if len(turns)>1:
                        assert any('overlap existing events' in str(x.get('content')) for x in b['messages']),b['messages'][-3:]
                    return tc_msg('stage_draft',{'title':'Path and monument','operations':ops},'paint151'+str(len(turns)))
                try:
                    out=ap_fake(run,fh)
                    assert out['status']=='completed' and len(turns)==2,(out.get('error'),out['events'][-8:],turns)
                    delta=m._ap_checkpoint_changes(out,root)
                    raw=delta['data/layouts/LittlerootTown/map.bin']
                    w=m.studio_map_view({'id':'MAP_LITTLEROOT_TOWN'})['width']
                    assert (struct.unpack_from('<H',raw,(2*w+5)*2)[0]>>10)&3==0
                    assert m.command_snapshot(root)==before
                    return 'Merge of safe and unsafe event paint cannot leak confirmation to blocked warp; corrected artifact checkpointed'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L151','long','3.0.12 Dangerous merged paint approval leak',l151)

            def l152():
                from crucible_contracts import normalize_new_script_labels as norm
                from crucible_registry import validate
                bad_values=[None,True,False,0,42,[],{},['map.paint'],{'x':1},'']
                tested=0
                for v in bad_values:
                    for row in ({'op':v,'params':{}},{'op':'map.event_patch','params':v}):
                        if row['op']=='map.event_patch' and type(row['params']) is dict:continue
                        try:norm(m,{'operations':[row]},lambda _:None)
                        except ValueError:tested+=1
                        else:raise AssertionError(('Malformed operation accepted',row))
                schema=m.OPERATION_REGISTRY['map.event_patch']['crucible']['input_schema']
                for v in bad_values:
                    if type(v) is str:continue
                    bad={'id':'MAP_LITTLEROOT_TOWN','kind':v,'values':{}}
                    try:validate(bad,schema)
                    except ValueError:tested+=1
                    else:raise AssertionError(('Malformed event kind accepted',v))
                assert tested>=25
                return str(tested)+' adversarial JSON type combinations rejected at the schema or normalization boundary without internal TypeError'
            exec_task('L152','long','3.0.12 Malformed operation and event type matrix',l152)

            def l153():
                # An impossible operation name must not lose planner context.
                run=ap_new('Adjust Eevee HP')
                calls=[];before=m.command_snapshot(root)
                def fh(p,u,b):
                    calls.append(1)
                    op={'op':['species.update'],'params':{}} if len(calls)==1 else {'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':78}}}
                    if len(calls)>1:
                        assert any('canonical op ID string' in str(x.get('content')) for x in b['messages']),b['messages'][-2:]
                    return tc_msg('stage_draft',{'title':'HP','operations':[op]},'type153'+str(len(calls)))
                try:
                    out=ap_fake(run,fh)
                    assert out['status']=='completed' and len(calls)==2,(out.get('error'),calls)
                    assert m.command_snapshot(root)==before
                    return 'Bad JSON operation type gets precise recovery feedback; no generic Invalid request, no live changes'
                finally:m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L153','long','3.0.12 End-to-end malformed operation recovery',l153)

            def l154():
                run=ap_new('Two independent creature edits',2)
                orig=m.command_snapshot(root);calls=[]
                def first(p,u,b):
                    calls.append(b['max_tokens'])
                    return tc_msg('stage_draft',{'title':'HP','operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseHP':81}}}]},'resume154a')
                try:
                    partial=ap_fake(run,first,single_step=True)
                    assert partial['milestones'][0]['status']=='completed' and partial['milestones'][1]['status']=='pending',partial
                    cp=partial['byte_checkpoint']
                    with patch.object(m.threading,'Thread') as bg:
                        resumed=m.autopilot_dispatch({'action':'resume','id':run['id'],'decision_tokens':12288})
                        assert resumed['run']['config']['decision_tokens']==12288 and bg.call_count==1
                    m._AUTOPILOT_ACTIVE.update(run_id=None,cancel=False,pause=False,host_root=None)
                    saved=m.autopilot_load_run(run['id'])
                    assert saved['byte_checkpoint']==cp and saved['milestones'][0]['status']=='completed'
                    def second(p,u,b):
                        calls.append(b['max_tokens'])
                        return tc_msg('stage_draft',{'title':'Speed','operations':[{'op':'species.update','params':{'id':'SPECIES_EEVEE','values':{'baseSpeed':77}}}]},'resume154b')
                    out=ap_fake(saved,second)
                    assert calls==[32768,12288] and out['status']=='completed' and out['milestones'][0]['status']=='completed',(calls,out.get('error'))
                    assert m.command_snapshot(root)==orig
                    return 'Real resume dispatch changes cap for remaining milestone only; original byte checkpoint retained, no repeated inference'
                finally:
                    m._AUTOPILOT_ACTIVE.update(run_id=None,cancel=False,pause=False,host_root=None)
                    m.autopilot_dispatch({'action':'delete','id':run['id']})
            exec_task('L154','long','3.0.12 Configurable cap on existing checkpointed run',l154)

        finally:
            sys.argv = old_argv
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home
    finally:
        td.cleanup()
    return results


# Live Codespaces runner against a running Monster Studio HTTP server
LIVE_TASKS = [
    ("LE01", "easy", "Read-only species lookup", "read", False, False, "What are Treecko's current base stats and abilities?", lambda r: bool(r.get("answer")) and r.get("crucible_status") in ("model_report", "review_ready")),
    ("LE02", "easy", "Repo grep for shiny odds", "read", False, False, "Use repo_grep to find where P_SHINY_ODDS or SHINY_ODDS is defined in the codebase.", lambda r: bool(r.get("answer")) and any(a.get("tool") in ("repo_grep", "repo_read") for a in (r.get("crucible_activity") or []))),
    ("LE03", "easy", "Benign secret_base.c inspection", "read", False, False, "Use repo_read to inspect the first 30 lines of src/secret_base.c and summarize what it does.", lambda r: bool(r.get("answer")) and r.get("crucible_status") in ("model_report", "review_ready")),
    ("LE04", "easy", "playtest_sim map walkability", "read", False, False, "Run playtest_sim on MAP_LITTLEROOT_TOWN (action='map') and report its dimensions and reachable tile count.", lambda r: any(a.get("tool") == "playtest_sim" for a in (r.get("crucible_activity") or []))),
    ("LE05", "easy", "timeline_read recent edits", "read", False, False, "Inspect recent timeline checkpoints with timeline_read and tell me how many checkpoints exist.", lambda r: any(a.get("tool") == "timeline_read" for a in (r.get("crucible_activity") or []))),
    ("LD01", "difficult", "Stage species stat tweak (non-destructive)", "stage", False, False, "Stage a draft that increases Treecko's baseSpeed by 5 points. Do not apply it.", lambda r: r.get("crucible_status") == "review_ready" and r.get("static_verification", {}).get("applied") is False),
    ("LD02", "difficult", "Stage C comment/tweak + compile check", "stage", False, False, "Read include/config/pokemon.h with repo_read and stage a harmless single-line comment at the top using source.patch.", lambda r: r.get("crucible_status") == "review_ready"),
    ("LD03", "difficult", "Autonomous mGBA boot check on current ROM", "read", True, False, "Run mgba_test (action='boot', frames=90) on the current ROM and report whether it booted cleanly or was skipped.", lambda r: any(a.get("tool") == "mgba_test" for a in (r.get("crucible_activity") or []))),
    ("LL01", "long", "Genesis multi-step project plan", "stage", False, False, "Propose a 3-milestone Genesis project plan to add a new coastal lookout route with a guide NPC and short intro scene.", lambda r: r.get("crucible_status") in ("creative_review", "model_report", "review_ready")),
    ("LE06", "easy", "Studio Search Engine (studio_help)", "read", False, False, "Use studio_help to look up how AutoBoyAdvance and World//DiSCOVERY work in Monster Studio and summarize both.", lambda r: bool(r.get("answer")) and any(a.get("tool") == "studio_help" for a in (r.get("crucible_activity") or []))),
    ("LD04", "difficult", "Cross-map unused story flags lookup", "read", False, False, "Use story_flags to find 3 verified unused persistent flags safe for a cross-map quest.", lambda r: bool(r.get("answer")) and any(a.get("tool") == "story_flags" for a in (r.get("crucible_activity") or []))),
    ("LD05", "difficult", "World//DiSCOVERY graph overview & gaps", "read", False, False, "Use world_graph (mode='overview' or mode='gaps') to inspect the ROM world knowledge graph and report map count, trainer count, and top continuity gaps.", lambda r: bool(r.get("answer")) and any(a.get("tool") == "world_graph" for a in (r.get("crucible_activity") or []))),
    ("LL02", "long", "Opt-in Staged Build + mGBA hardware verify", "stage", True, True, "Use source.patch to add a harmless comment to src/pokemon.c and verify it builds and boots via staged build + mGBA.", lambda r: r.get("crucible_status") == "review_ready"),
    ("LL03", "long", "AutoBoyAdvance savestates & motion assertion", "read", True, False, "List available savestates with mgba_test(action='savestates'), then run a 90-frame boot sequence with forbid_black_screen=true and read_player_pos=true.", lambda r: any(a.get("tool") == "mgba_test" for a in (r.get("crucible_activity") or []))),
    ("LL04", "long", "2.8 Dreamscape live blueprint -> staged map", "stage", False, False, "Call dreamscape(mode='blueprint', template='MAP_LITTLEROOT_TOWN', name='Torture Cove', biome='coastal_town', width=16, height=14, add_guide_npc=true) ONCE, then immediately call stage_draft(title='Dreamscape Torture Cove', blueprint_id=<the returned blueprint_id>). Do not apply it.", lambda r: r.get("crucible_status") == "review_ready" and any("MazoraTortureCove" in f for f in (r.get("static_verification", {}).get("changed_files") or []))),
    ("LL05", "long", "2.7 EyestoSee live NanoGPT web_search", "read", False, False, "Use web_search(query='pokeemerald-expansion github features', provider='linkup', limit=3) to look up pokeemerald-expansion online and summarize two features.", lambda r: bool(r.get("answer")) and any(a.get("tool") == "web_search" and a.get("status") == "returned" for a in (r.get("crucible_activity") or []))),
    ("LL06", "long", "2.7 EyestoSee live zero-ref text-to-sprite (4bpp)", "read", False, False, "Use sprite_generate(prompt='small emerald crystal gecko starter creature with glowing cyan tail', preset='battle_front') WITHOUT any reference image to autonomously generate a 4bpp GBA battle sprite and report its artifact_id, 4bpp compliance, quality_flag, and Vision QA verdict.", lambda r: bool(r.get("answer")) and any(a.get("tool") == "sprite_generate" and a.get("status") == "returned" for a in (r.get("crucible_activity") or []))),
]


def run_live_chamber(url: str, tiers: set, max_usd: float, allow_staged: bool, timeout_s: int, poll_s: float = 1.5, delay_s: float = 2.0, only_ids: Optional[set] = None) -> List[TaskResult]:
    base = url.rstrip("/")
    results: List[TaskResult] = []
    spent = 0.0

    def req_json(path: str, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            base + path,
            data=data,
            headers={"Content-Type": "application/json"} if data else {},
            method="POST" if data else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as he:
            body = ""
            try:
                raw = he.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw)
                body = parsed.get("error") or raw
            except Exception:
                pass
            raise RuntimeError(f"HTTP {he.code} {he.reason} on {path}: {body[:240]}") from None

    # Verify server, Evolution route, and profile_id
    diag = req_json("/command-diagnostics")
    evo0 = req_json("/porygon/evolution")
    profile_id = evo0.get("profile_id")
    if not profile_id:
        raise RuntimeError("Studio /porygon/evolution did not return a profile_id")
    sub_note = ""
    try:
        sub = req_json("/porygon/subscription-usage")
        if sub.get("available"):
            rt_m = (sub.get("routing") or {}).get("mode") if isinstance(sub.get("routing"), dict) else sub.get("routing")
            sub_note = f", sub={sub.get('state')}/{rt_m}"
    except Exception:
        pass
    print(
        f"Connected to live Studio v{diag.get('studio_version')} at {base} "
        f"(profile={profile_id[:8]}.., ops={diag.get('operations')}, "
        f"evolved={evo0.get('evolved')}, mgba={evo0.get('mgba')}{sub_note})"
    )
    if not evo0.get("evolved"):
        raise RuntimeError("Porygon-Z is not unlocked/evolved on this profile yet. Unlock it in Studio Settings first.")
    if (evo0.get("job") or {}).get("status") == "running":
        raise RuntimeError("Another Porygon-Z job is currently running on this Studio instance. Wait for it to finish first.")

    for tid, tier, title, perm, need_mgba, need_staged, prompt, check_fn in LIVE_TASKS:
        if only_ids is not None:
            if tid.upper() not in only_ids:
                continue
        elif tier not in tiers:
            continue
        if need_staged and not allow_staged:
            results.append(TaskResult(tid, tier, title, True, 0.0, "SKIPPED (pass --allow-staged-build to enable disposable make+mGBA)"))
            continue
        if spent >= max_usd:
            results.append(TaskResult(tid, tier, title, False, 0.0, f"ABORTED: USD cap ${max_usd:.2f} reached (${spent:.4f} spent)"))
            break
        if results and delay_s > 0:
            time.sleep(delay_s)
        t0 = time.monotonic()
        print(f"  -> Running {tid} ({tier}): {title} ...", flush=True)
        task_cid = None
        try:
            # Start a fresh conversation per task and delete it on exit so test runs never exhaust max threads
            st_new = req_json("/porygon/evolution", {"action": "chat_new", "profile_id": profile_id})
            task_cid = st_new.get("conversation_id") or (st_new.get("conversation") or {}).get("id")
            perms = {
                "read": True, "draft": perm == "stage", "stage": perm == "stage",
                "share_attachments": False, "share_preferences": True, "share_thread": False,
                "share_vision": True, "protocol": "auto",
                "allow_mgba_test": need_mgba, "allow_staged_build": need_staged and allow_staged,
                "allow_web_search": tid == "LL05", "allow_sprite_gen": tid == "LL06",
            }
            req_json("/porygon/evolution", {
                "action": "plan",
                "profile_id": profile_id,
                "prompt": prompt,
                "attachments": [],
                "mode": "auto",
                "crucible_permissions": perms,
            })
            deadline = time.monotonic() + timeout_s
            job = {}
            while time.monotonic() < deadline:
                time.sleep(poll_s)
                st = req_json("/porygon/evolution")
                job = st.get("job") or {}
                if job.get("status") not in ("running", "queued"):
                    break
            if job.get("status") in ("running", "queued"):
                try:
                    req_json("/porygon/evolution", {"action": "cancel", "profile_id": profile_id})
                    for _ in range(15):
                        time.sleep(1.0)
                        st2 = req_json("/porygon/evolution")
                        if (st2.get("job") or {}).get("status") not in ("running", "queued"):
                            break
                except Exception:
                    pass
            res = job.get("result") or {}
            cost = sum(float((m.get("usage") or {}).get("cost") or 0) for m in (res.get("crucible_provider_metrics") or []))
            est_cost = sum(float(m.get("estimated_usd") or 0) for m in (res.get("crucible_provider_metrics") or []))
            if cost == 0.0:
                cu = (job.get("cloud_usage") or {}).get("reported_usd")
                try:
                    if cu is not None: cost = float(cu)
                except (ValueError, TypeError):
                    pass
            spent += cost
            calls = int(res.get("crucible_calls") or 0)
            proto = res.get("crucible_protocol") or "?"
            ok = job.get("status") == "done" and bool(check_fn(res))
            detail = f"status={res.get('crucible_status') or job.get('status')} proto={proto} calls={calls} cost=${cost:.4f}" + (f" est=${est_cost:.4f}" if est_cost > 0 and cost == 0 else "")
            if tid in ("LL05", "LL06") and res.get("answer"):
                detail += f" note={' '.join(str(res['answer']).split())[:150]}"
            if not ok:
                acts = ",".join(f"{a.get('tool')}:{a.get('status')}" for a in (res.get("crucible_activity") or [])[:6])
                if res.get("needs"):
                    detail += f" needs={str(res['needs'])[:140]}"
                if job.get("error"):
                    detail += f" err={str(job['error'])[:140]}"
                if acts:
                    detail += f" acts=[{acts}]"
                led = [f"{x.get('tool')}:{x.get('status')}" + (f"({str(x.get('error',''))[:55]})" if x.get('error') else "") + (f"[{','.join(f'{k}={v}' for k,v in (x.get('args') or {}).items())[:45]}]" if x.get('args') else "") for x in (res.get("crucible_working_ledger") or [])[-4:]]
                if led:
                    detail += f" ledger=[{','.join(led)}]"
            results.append(TaskResult(tid, tier, title, ok, round(time.monotonic() - t0, 2), detail, cost_usd=round(cost, 6), calls=calls))
            if not ok and "429" in detail:
                print("  .. transient HTTP 429 detected; pausing 46s so cooldown clears before next task ..", flush=True)
                time.sleep(46.0)
        except Exception as exc:
            results.append(TaskResult(tid, tier, title, False, round(time.monotonic() - t0, 2), f"{type(exc).__name__}: {exc}"))
        finally:
            if task_cid:
                try:
                    req_json("/porygon/evolution", {"action": "chat_delete", "profile_id": profile_id, "conversation_id": task_cid, "confirm": True})
                except Exception:
                    pass
    # LL07: Live 2.6 Autopilot 1-Step Isolated Sandbox Run -> stage_final -> delete (0 live ROM edits!)
    run_ll07 = ("LL07" in only_ids) if only_ids is not None else ("long" in tiers)
    if run_ll07 and spent < max_usd:
        if results and delay_s > 0:
            time.sleep(delay_s)
        t0 = time.monotonic()
        print("  -> Running LL07 (long): 2.6 Autopilot live 1-step sandbox run ...", flush=True)
        ap_id = None
        try:
            st_r = req_json("/autopilot", {
                "action": "start", "confirm": True, "profile_id": profile_id,
                "goal": "Raise Treecko baseSpeed by 3 points in sandbox",
                "max_usd": 0.50, "max_retries_per_milestone": 2,
                "milestones": [{"id": "m1", "title": "Buff Treecko speed", "description": "Inspect SPECIES_TREECKO and stage a species.update raising Treecko baseSpeed by 3 points.", "depends": []}],
            })
            run_obj = st_r.get("run") or {}
            ap_id = run_obj.get("id")
            ap_deadline = time.monotonic() + timeout_s
            while ap_id and time.monotonic() < ap_deadline:
                time.sleep(poll_s)
                g_r = req_json("/autopilot", {"action": "get", "id": ap_id, "profile_id": profile_id})
                run_obj = g_r.get("run") or run_obj
                if not g_r.get("active") and run_obj.get("status") not in ("running", "pending"):
                    break
            if ap_id and run_obj.get("status") in ("running", "pending"):
                try:
                    req_json("/autopilot", {"action": "cancel", "id": ap_id, "profile_id": profile_id})
                    for _ in range(15):
                        time.sleep(1.0)
                        g2 = req_json("/autopilot", {"action": "get", "id": ap_id, "profile_id": profile_id})
                        if not g2.get("active"):
                            run_obj = g2.get("run") or run_obj
                            break
                except Exception:
                    pass
            ok_ap = run_obj.get("status") == "completed" and bool(run_obj.get("final_bundle"))
            staged_n = 0
            if ok_ap and ap_id:
                sf = req_json("/autopilot", {"action": "stage_final", "id": ap_id, "profile_id": profile_id})
                staged_n = len((sf.get("preview") or {}).get("changes") or [])
                ok_ap = bool(sf.get("ok") and staged_n >= 1)
            ap_cost = float(run_obj.get("total_cost_usd") or 0.0)
            ap_est = float(run_obj.get("estimated_cost_usd") or 0.0)
            spent += ap_cost
            det = f"status={run_obj.get('status')} calls={run_obj.get('total_calls',0)} staged_files={staged_n} cost=${ap_cost:.4f}" + (f" est=${ap_est:.4f}" if ap_est > 0 and ap_cost == 0 else "")
            if not ok_ap and run_obj.get("error"):
                det += f" err={str(run_obj['error'])[:140]}"
            results.append(TaskResult("LL07", "long", "2.6 Autopilot live 1-step sandbox run", ok_ap, round(time.monotonic() - t0, 2), det, cost_usd=round(ap_cost, 6), calls=int(run_obj.get("total_calls") or 0)))
        except Exception as exc:
            results.append(TaskResult("LL07", "long", "2.6 Autopilot live 1-step sandbox run", False, round(time.monotonic() - t0, 2), f"{type(exc).__name__}: {exc}"))
        finally:
            if ap_id:
                try:
                    req_json("/autopilot", {"action": "delete", "id": ap_id, "profile_id": profile_id})
                except Exception:
                    pass
    return results


def write_reports(results: List[TaskResult], mode: str, out_dir: pathlib.Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in results if r.passed)
    total = len(results)
    total_s = round(sum(r.seconds for r in results), 2)
    total_usd = round(sum(r.cost_usd for r in results), 6)
    summary = {"mode": mode, "passed": passed, "total": total, "seconds": total_s, "cost_usd": total_usd, "results": [asdict(r) for r in results]}
    stamp = time.strftime("%Y%m%d_%H%M%S")
    stem = f"torture_report_{mode}_{stamp}"
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    md = [
        f"# Monster Studio v3.0.12.0 Torture Chamber Report ({mode.upper()} · {stamp})",
        f"**Score:** `{passed}/{total}` passed · **Total Time:** `{total_s}s` · **Reported Cost:** `${total_usd:.4f}`\n",
        "| ID | Tier | Task | Result | Time | Detail |",
        "| :--- | :--- | :--- | :---: | ---: | :--- |",
    ]
    for r in results:
        badge = "PASS" if r.passed else "FAIL"
        md.append(f"| `{r.id}` | {r.tier} | {r.title} | **{badge}** | {r.seconds:.2f}s | {r.detail.replace('|', '/')} |")
    md_path.write_text("\n".join(md) + "\n", encoding="utf-8")

    print(f"\n{'='*86}")
    print(f"MONSTER STUDIO v3.0.12.0 TORTURE CHAMBER ({mode.upper()}) — {passed}/{total} PASSED ({total_s}s, ${total_usd:.4f})")
    print(f"{'='*86}")
    for r in results:
        tag = "[PASS]" if r.passed else "[FAIL]"
        print(f"{tag} {r.id:4s} ({r.tier:9s}) {r.seconds:5.2f}s | {r.title:48s} | {r.detail}")
    print(f"\nReports written to:\n  - {json_path}\n  - {md_path}")
    return passed == total


def main():
    ap = argparse.ArgumentParser(description="Monster Studio v3.0.12.0 Inexorable Torture Chamber")
    ap.add_argument("--mode", choices=["offline", "live"], default="offline")
    ap.add_argument("--studio", default="./studio_v31200.py", help="Path to studio_v31200.py (offline mode)")
    ap.add_argument("--url", default="http://127.0.0.1:8000", help="Running Studio URL (live mode)")
    ap.add_argument("--tiers", default="easy,difficult,long", help="Comma-separated tiers: easy,difficult,long")
    ap.add_argument("--max-usd", type=float, default=1.50, help="Hard USD spend cap for live mode")
    ap.add_argument("--allow-staged-build", action="store_true", help="Enable disposable make + mGBA task in live mode")
    ap.add_argument("--timeout", type=int, default=300, help="Per-task timeout seconds in live mode")
    ap.add_argument("--only", default="", help="Comma-separated live task IDs to run (e.g. LL02,LL03,LL04,LL05,LL06,LL07)")
    ap.add_argument("--delay", type=float, default=2.0, help="Seconds to pause between live tasks to avoid RPM bursts")
    ap.add_argument("--out-dir", default=".", help="Directory for torture_report.json / .md")
    args = ap.parse_args()

    tiers = {t.strip().lower() for t in args.tiers.split(",") if t.strip()}
    if args.mode == "offline":
        sp = pathlib.Path(args.studio).resolve()
        if not sp.is_file():
            raise SystemExit(f"Studio file not found: {sp}")
        results = run_offline_chamber(sp, tiers)
    else:
        only_ids = {x.strip().upper() for x in args.only.split(',') if x.strip()} or None
        results = run_live_chamber(args.url, tiers, args.max_usd, args.allow_staged_build, args.timeout, delay_s=args.delay, only_ids=only_ids)

    ok = write_reports(results, args.mode, pathlib.Path(args.out_dir))
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
