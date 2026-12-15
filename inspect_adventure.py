from pathlib import Path
import re
root=Path.cwd()
if not (root/'data/maps').is_dir():
    raise SystemExit('Run from the game repository root.')
out=root/'studio_adventure_report.txt'
seen=set()
with out.open('w',encoding='utf-8') as f:
    def emit(p,limit=180000):
        if not p.is_file() or p in seen:return
        seen.add(p)
        s=p.read_text(encoding='utf-8',errors='replace')
        f.write('\n\n===== '+str(p.relative_to(root))+' =====\n'+s[:limit])
        if len(s)>limit:f.write('\n[TRUNCATED]\n')
    for name in ['Makefile','data/event_scripts.s','data/maps/map_groups.json','data/layouts/layouts.json','include/constants/flags.h','include/constants/vars.h','include/constants/event_objects.h','include/constants/event_object_movement.h','include/constants/weather.h','include/constants/songs.h','include/constants/script.h','src/scrcmd.c','src/script.c','data/script_cmd_table.inc']:
        emit(root/name)
    for p in sorted((root/'asm').rglob('*')) if (root/'asm').exists() else []:
        if p.is_file() and re.search(r'script|movement|event',p.name,re.I) and p.suffix in ('.inc','.s','.h'):emit(p)
    maps=root/'data/maps'
    f.write('\n===== MAP FILE INDEX =====\n')
    for p in sorted(maps.rglob('*')):
        if p.is_file() and p.suffix in ('.json','.inc','.pory','.s'):f.write(str(p.relative_to(root))+'\n')
    for name in ['LittlerootTown','LittlerootTown_BrendansHouse_1F','LittlerootTown_ProfessorBirchsLab','Route101','Route103','PetalburgWoods','OldaleTown','RustboroCity_Gym','PetalburgCity_Gym','SootopolisCity']:
        d=maps/name
        if d.is_dir():
            for p in sorted(d.iterdir()):
                if p.suffix in ('.json','.inc','.pory','.s'):emit(p)
    for p in sorted(root.glob('*.mk')):emit(p,60000)
    for p in sorted(root.glob('make_tools/**/*.mk')):emit(p,60000)
    for p in sorted(root.glob('data/scripts/*')):
        if p.is_file() and re.search(r'movement|common|weather|cutscene',p.name,re.I):emit(p,60000)
print(f'Created {out.name} ({out.stat().st_size:,} bytes; {len(seen)} source files).')
