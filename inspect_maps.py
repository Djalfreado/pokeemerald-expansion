#!/usr/bin/env python3
"""Read-only Mazora map inspection. Run from the repository root."""
from pathlib import Path
import zipfile, json, subprocess

root = Path.cwd().resolve()
if not (root/'data/maps').is_dir() or not (root/'src').is_dir():
    raise SystemExit('Run this from the pokeemerald-expansion repository root.')
out = root/'mazora_map_inspection.zip'
files = set()
missing = []
def add(rel, extensions=None):
    p = root/rel
    if not p.exists():
        missing.append(str(rel)); return
    for f in ([p] if p.is_file() else p.rglob('*')):
        if f.is_file() and not f.is_symlink() and (extensions is None or f.suffix.lower() in extensions):
            files.add(f.relative_to(root))

# All layouts and tilesets allow cross-checking format and shared assets.
for rel in ['data/layouts','data/tilesets','graphics/tilesets','data/maps/map_groups.json','data/maps/connections.inc','data/maps/headers.inc','data/maps/events.inc','data/maps/scripts.inc','graphics/object_events','src/data/object_events','src/data/tilesets','tools/mapjson','tools/gbagfx','tools/tileset','include/constants/metatile_behaviors.h','include/constants/metatile_labels.h','include/constants/map_types.h','include/constants/event_objects.h','include/constants/fieldmap.h','include/fieldmap.h','include/global.fieldmap.h','include/event_object_movement.h','include/metatile_behavior.h','src/fieldmap.c','src/field_camera.c','src/field_screen_effect.c','src/metatile_behavior.c','src/tileset_anims.c','src/event_object_movement.c','src/overworld.c','src/field_player_avatar.c','src/data/fieldmap','Makefile','graphics_file_rules.mk','map_data_rules.mk','tileset_rules.mk']:
    add(rel)
for name in ['LittlerootTown','Route101','LittlerootTown_BrendansHouse_1F','LittlerootTown_BrendansHouse_2F','OldaleTown']:
    add('data/maps/'+name)
# Map metadata for all locations, without collecting every script.
for p in (root/'data/maps').glob('*/map.json'):
    add(p.relative_to(root))
# Find alternative source filenames used by different expansion revisions.
for folder in ['include','src','data','tools']:
    for p in (root/folder).rglob('*'):
        if p.is_file() and p.suffix in {'.c','.h','.inc','.mk','.json','.cpp','.hpp','.py'} and any(s in p.name.lower() for s in ['tileset','metatile','fieldmap','map_layout','map_group','mapjson','object_event_graphics']):
            add(p.relative_to(root))
try:
    commit = subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip()
except Exception:
    commit = 'unknown'
manifest = {'commit':commit,'file_count':len(files),'missing_optional_paths':missing,'files':[str(p) for p in sorted(files)]}
with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
    for p in sorted(files):
        z.write(root/p,str(p))
    z.writestr('inspection_manifest.json',json.dumps(manifest,indent=2))
print(f'Created {out.name}: {len(files)} files, {out.stat().st_size/1024/1024:.2f} MB')
print('Upload this ZIP to ChatGPT. Missing optional paths are recorded in the manifest.')
