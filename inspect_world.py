#!/usr/bin/env python3
"""Read-only Mazora Studio world source inspection. Run from repository root."""
from pathlib import Path
import json
import subprocess

root = Path.cwd()
if not (root/'src').is_dir() or not (root/'data').is_dir():
    raise SystemExit('Run this script from the pokeemerald-expansion repository root.')
out = root/'studio_world_report.txt'
patterns = ['src/starter_choose.c','src/*starter*.c','include/*starter*.h','src/data/*wild*','src/*wild_encounter*.c','src/data/*trainer*','src/data/trainers/*','include/constants/trainers.h','include/constants/trainer_types.h','include/trainer*.h','src/data/items.h','include/item.h','include/constants/items.h','src/shop.c','include/shop.h','data/maps/map_groups.json','data/maps/*/map.json','data/maps/*/scripts.inc','data/maps/*/scripts.pory','src/data/region_map/*','include/constants/region_map_sections.h','include/constants/weather.h','include/constants/map_types.h','include/constants/maps.h','include/constants/species.h','include/config/*overworld*','data/layouts/layouts.json','asm/macros/*event*','src/scrcmd.c','include/constants/flags.h','include/constants/vars.h']
seen=set()
with out.open('w',encoding='utf-8') as f:
    def emit(s=''): print(s,file=f)
    emit('MAZORA STUDIO WORLD INSPECTION')
    try: emit(subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())
    except Exception: pass
    emit('\n=== SOURCE INVENTORY ===')
    for folder in ['src/data','data/maps','data/layouts','include/constants','asm/macros']:
        p=root/folder
        if p.exists():
            emit(folder+': '+', '.join(sorted(x.name for x in p.iterdir())))
    for pattern in patterns:
        matches=sorted(root.glob(pattern))
        if not matches: emit('\nNOT FOUND: '+pattern)
        for p in matches:
            if not p.is_file() or p in seen: continue
            seen.add(p)
            rel=p.relative_to(root).as_posix()
            if p.suffix not in {'.c','.h','.json','.inc','.pory','.txt'}: continue
            lines=p.read_text(encoding='utf-8',errors='replace').splitlines()
            # Representative map files; inventory above retains all location names.
            if rel.startswith('data/maps/') and p.parent.name!='maps' and not any(x in p.parent.name for x in ['Littleroot','Oldale','Route101','Route102','Route103','Petalburg','Rustboro']): continue
            limit=600 if 'wild_encounters.json' in rel else 350
            if 'starter' in rel or rel.endswith('map_groups.json'): limit=2500
            emit(f'\n=== {rel} ({len(lines)} lines) ===')
            for i,line in enumerate(lines[:limit],1): emit(f'{i}: {line}')
            if len(lines)>limit: emit(f'[Excerpt: first {limit} lines; {len(lines)-limit} omitted]')
    emit('\n=== END REPORT ===')
print(f'Report saved: {out.name} ({out.stat().st_size:,} bytes)')
