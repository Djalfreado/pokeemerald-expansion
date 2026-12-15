from pathlib import Path
import re
root=Path('.')
patterns=['src/data/battle_moves*','src/data/moves*','src/data/abilities*','src/data/text/*abilit*','src/data/text/*move*','src/data/pokemon/species_info/gen_3_families.h','src/data/pokemon/*pokedex*','src/*type*','include/constants/*type*','include/constants/abilities.h','include/constants/battle_move_effects.h','include/pokemon.h','src/data/graphics/pokemon.h']
with open('studio_v04_report.txt','w') as out:
 for pat in patterns:
  for p in root.glob(pat):
   if p.is_dir():
    out.write(f'\n=== {p} directory ===\n'+ '\n'.join(str(x) for x in p.iterdir())+'\n');continue
   s=p.read_text(errors='replace');out.write(f'\n=== {p} ===\n')
   if 'gen_3_families' in str(p):
    m=re.search(r'\[SPECIES_TREECKO\]',s);out.write(s[max(0,m.start()-1000):m.start()+6500] if m else s[:4000])
   elif 'graphics/pokemon.h' in str(p):
    for line in s.splitlines():
     if 'gMonIconPalettes' in line or 'gMonIcon_Treecko' in line:out.write(line+'\n')
   else:out.write(s[:18000])
 for p in root.glob('graphics/pokemon/**/*'):
  if p.is_file() and ('icon' in p.name.lower() and 'pal' in p.name.lower()):out.write(str(p)+'\n')
print('Created studio_v04_report.txt (read-only inspection)')
