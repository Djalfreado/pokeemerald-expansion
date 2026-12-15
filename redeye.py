from pathlib import Path
import re
root = Path('src/data/pokemon')
if not root.is_dir():
    raise SystemExit('Run this from the pokeemerald-expansion repository root.')
pattern = re.compile(r'(\.speciesName\s*=\s*(?:_\s*\(\s*)?")(Treecko|TREECKO)(")')
matches = []
for p in root.rglob('*.h'):
    s = p.read_text()
    for m in pattern.finditer(s):
        matches.append((p,s,m))
if len(matches) != 1:
    raise SystemExit(f'Expected one Treecko species name, found {len(matches)}. No files changed.')
p,s,m = matches[0]
name = 'REDEYE' if m.group(2).isupper() else 'Redeye'
p.write_text(s[:m.start(2)] + name + s[m.end(2):])
print(f'Success: Treecko renamed to {name} in {p}')
