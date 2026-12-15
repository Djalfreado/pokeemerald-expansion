from pathlib import Path
import re
root = Path('src/data/pokemon')
if not root.is_dir():
    raise SystemExit('Run from the Emerald Expansion repository root.')
pattern = re.compile(r'\.speciesName\s*=\s*(?:_\s*\(\s*)?"(?:Redeye|REDEYE|Treecko|TREECKO)"')
for p in root.rglob('*.h'):
    s = p.read_text()
    for m in pattern.finditer(s):
        starts = list(re.finditer(r'\[SPECIES_[A-Z0-9_]+\]\s*=\s*\{', s[:m.start()]))
        start = starts[-1].start() if starts else max(0,m.start()-2000)
        nxt = re.search(r'\[SPECIES_[A-Z0-9_]+\]\s*=\s*\{',s[m.end():])
        end = m.end()+nxt.start() if nxt else min(len(s),m.end()+5000)
        print('FILE:',p)
        print('--- SPECIES FIELDS ---')
        for line in s[start:end].splitlines():
            if re.search(r'\[SPECIES_|\.base(?:HP|Attack|Defense|Speed|SpAttack|SpDefense)\b|\.types\b|\.abilities\b|\.speciesName\b|\.frontPic\b',line):
                print(line.strip())
        print('--- END ---')
for p in [Path('include/constants/pokemon.h'),Path('include/constants/abilities.h'),Path('include/constants/species.h'),Path('pokeemerald.gba')]:
    print(str(p), 'FOUND' if p.is_file() else 'NOT FOUND')
