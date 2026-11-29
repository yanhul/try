import json,re,os,io,sys,collections,zipfile
def check_zip(p):
    bad=zipfile.ZipFile(p).testzip()
    if bad is not None: raise ValueError(f'ZIP loi CRC: {p} ({bad})')
from gd import S
from googleapiclient.http import MediaIoBaseDownload
fs=json.load(open('files.json'))
sel=[f for f in fs if '/LỚP 4/' in f['path'] and 'document' in f['mimeType']]
keep,skip=[],[]
for f in sel:
    n=f['name']
    if re.search(r'kịch bản|kich ban|letswatch|let_s watch|_MH_|script|^KB ',n,re.I) or not re.search(r'polish',n,re.I): skip.append(f['path'])
    else: keep.append(f)
print('keep',len(keep),'skip',len(skip)); [print(' skip',s) for s in skip]
os.makedirs('g4',exist_ok=True)
for f in keep:
    out='g4/'+f['id']+'.docx'; f['local']=out
    meta=out+'.meta'
    if os.path.exists(out) and os.path.exists(meta) and open(meta).read()==f['modifiedTime']:
        try:
            check_zip(out); continue   # dung phien ban + nguyen ven
        except Exception: pass
    if f['mimeType']=='application/vnd.google-apps.document':
        req=S.files().export_media(fileId=f['id'],mimeType='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
    else: req=S.files().get_media(fileId=f['id'],supportsAllDrives=True)
    buf=io.FileIO(out+'.part','wb'); d=MediaIoBaseDownload(buf,req); done=False
    while not done: _,done=d.next_chunk()
    buf.close(); check_zip(out+'.part')
    os.replace(out+'.part',out); open(meta,'w').write(f['modifiedTime'])
import zipfile,hashlib
for f in keep:
    check_zip(f['local']); f['sha1']=hashlib.sha1(open(f['local'],'rb').read()).hexdigest()
def slot(n):
    m=re.search(r'review\s*(\d)',n,re.I)
    if m: return f'R{m.group(1)}'
    return 'U%d L%s'%(int(re.search(r'U\s*(\d+)',n).group(1)),re.search(r'L\s*(\d)',n).group(1))
for f in keep: f['slot']=slot(f['name'])
need={f'U{u} L{l}' for u in range(1,21) for l in (1,2,3)}|{f'R{i}' for i in range(1,5)}
have=collections.Counter(f['slot'] for f in keep)
miss=need-set(have); dup=[k for k,v in have.items() if v>1]; extra=set(have)-need
assert not(miss or dup or extra), f'Manifest loi: thieu {sorted(miss)}, trung {dup}, thua {sorted(extra)}'
json.dump(keep,open('g4.json','w'),ensure_ascii=False)
print(set(f['mimeType'] for f in keep))
