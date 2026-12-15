from pathlib import Path
import re
from PIL import Image
root=Path('.')
out=[]
for p in [Path('include/constants/moves.h'),Path('include/constants/items.h'),Path('include/constants/pokemon_icon.h'),Path('src/pokemon_icon.c'),Path('include/config/pokemon.h'),Path('src/data/pokemon/species_info.h')]:
 if p.exists():
  s=p.read_text(); out.append(f'\n=== {p} ===\n')
  if 'moves.h' in str(p) or 'items.h' in str(p): out.append(s[:4500])
  else:
   for m in re.finditer(r'(?im)^.*(?:palette|learnset|P_GBA_STYLE_SPECIES_ICONS).*$',s):
    out.append(s[max(0,m.start()-100):min(len(s),m.end()+180)])
for p in Path('graphics/pokemon/treecko').glob('icon*.png'):
 im=Image.open(p); out.append(f'{p}: {im.size}, {im.mode}, palette={im.getpalette()}, info={im.info}')
for p in Path('graphics').rglob('*'):
 if p.is_file() and 'icon' in str(p).lower() and p.suffix=='.pal' and 'pokemon/' not in str(p):
  out.append(f'{p}:\n'+p.read_text(errors='replace')[:2000])
Path('studio_v03_extra.txt').write_text('\n'.join(out))
print('Created studio_v03_extra.txt')
