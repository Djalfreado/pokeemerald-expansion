#!/usr/bin/env python3
"""Read-only graphics diagnostic for Monster Studio."""
from pathlib import Path
import re, struct
root=Path(__file__).resolve().parent
out=[]
def emit(s): out.append(str(s))
for p in (root/'graphics').rglob('*'):
    if p.is_file() and 'treecko' in str(p.relative_to(root)).lower():
        emit(str(p.relative_to(root)))
        if p.suffix.lower()=='.png':
            b=p.read_bytes(); w,h,depth,kind=struct.unpack('>IIBB',b[16:26]); emit(f'  PNG {w}x{h}, bit depth {depth}, color type {kind}')
        elif p.suffix.lower()=='.pal': emit(p.read_text(errors='replace')[:400])
for base in ['src','include','graphics_file_rules.mk','spritesheet_rules.mk']:
    q=root/base
    paths=q.rglob('*') if q.is_dir() else [q]
    for p in paths:
        if not p.is_file() or p.suffix not in ('.h','.c','.mk'): continue
        for i,line in enumerate(p.read_text(errors='replace').splitlines(),1):
            if re.search(r'treecko|gMon\w*Treecko',line,re.I) and re.search(r'pic|palette|icon|graphics|anim|offset|size',line,re.I): emit(f'{p.relative_to(root)}:{i}: {line.strip()}')
try:
    import PIL
    emit('Pillow available: '+PIL.__version__)
except ImportError: emit('Pillow not installed')
report='\n'.join(out)
(root/'graphics_report.txt').write_text(report+'\n')
print(report)
print('\nReport saved to graphics_report.txt. No game assets changed.')
