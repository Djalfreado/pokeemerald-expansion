from pathlib import Path
root=Path(__file__).resolve().parent
out=[]
for folder in ['src','include','sound','graphics/pokemon/treecko']:
 for p in (root/folder).rglob('*'):
  if not p.is_file(): continue
  if folder.endswith('treecko') or ('cry' in p.name.lower() and folder=='sound'):
   out.append(str(p.relative_to(root)))
  if p.suffix in ('.c','.h','.s','.inc','.mk'):
   try: lines=p.read_text().splitlines()
   except (UnicodeError,OSError): continue
   for i,line in enumerate(lines):
    if any(x in line for x in ['sPicTable_Treecko','sAnimTable_Following','gObjectEventPic_Treecko','gShinyOverworldPalette_Treecko','CRY_TREECKO','Cry_Treecko','cry_treecko']):
     out.append(str(p.relative_to(root))+':'+str(i+1)+'\n'+'\n'.join(lines[max(0,i-4):i+18]))
for p in root.glob('*.mk'):
 if 'sound' in p.name or 'audio' in p.name: out.append(p.name+'\n'+p.read_text()[:30000])
(root/'studio_assets_report.txt').write_text('\n\n'.join(out));print('Created studio_assets_report.txt')
