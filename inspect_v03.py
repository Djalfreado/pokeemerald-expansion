from pathlib import Path
import re
root=Path(__file__).resolve().parent
out=[]
def add(s): out.append(str(s))
for p in (root/'src/data/pokemon').rglob('*.h'):
 s=p.read_text(errors='replace')
 m=re.search(r'\[SPECIES_TREECKO\]\s*=\s*\{',s)
 if m:
  end=re.search(r'\[SPECIES_\w+\]\s*=\s*\{',s[m.end():]); block=s[m.start():m.end()+end.start() if end else m.end()+6000]; add(f'\n=== {p.relative_to(root)} ===\n{block[:12000]}')
for folder in ['src/data/pokemon','src/data/graphics','include/constants','graphics/pokemon/treecko']:
 p=root/folder
 if p.exists():
  add(f'\n=== Files in {folder} ==='); add('\n'.join(str(x.relative_to(root)) for x in p.rglob('*') if x.is_file() and (folder!='src/data/graphics' or 'pokemon' in x.name)))
for folder in ['src/data/pokemon','src/data/graphics']:
 for p in (root/folder).rglob('*.h'):
  s=p.read_text(errors='replace'); matches=list(re.finditer(r'(?im)^.*(?:Treecko|TREECKO).*(?:Learnset|Teachable|Evolution|Icon)|^.*(?:Learnset|Teachable|Evolution|Icon).*(?:Treecko|TREECKO).*$',s))
  for m in matches[:12]: add(f'\n=== {p.relative_to(root)} ===\n'+s[max(0,m.start()-100):m.end()+1800])
for name in ['pokemon.h','evolution.h','moves.h']:
 p=root/'include/constants'/name
 if p.exists():
  s=p.read_text(); add(f'\n=== {p.relative_to(root)} constants ===\n'+'\n'.join(l for l in s.splitlines() if re.search(r'GROWTH_|EGG_GROUP_|EVO_|MON_(?:MALE|FEMALE|GENDERLESS)|PERCENT_FEMALE',l)))
(root/'studio_v03_report.txt').write_text('\n'.join(out)); print('Created studio_v03_report.txt in repository root')
