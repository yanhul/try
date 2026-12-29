import json,sys,os,collections
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))  # kd.py canh script, khong phai thu muc hien hanh
from kd import analyze
with open('g4.json',encoding='utf-8') as fh: keep=json.load(fh)
res=[]; errs=[]
need={f'U{u} L{l}' for u in range(1,21) for l in (1,2,3)}|{f'R{i}' for i in range(1,5)}
slots=[f.get('slot') for f in keep]
if set(slots)!=need or len(slots)!=64: sys.exit(f'DUNG – manifest sai: thieu {sorted(need-set(slots))}, so file {len(slots)}')
for f in keep:
    try: r=analyze(f['local'])
    except Exception as e: errs.append((f['name'],repr(e))); continue
    r['path']=f['path']; r['name']=f['name']; r['slot']=f.get('slot'); r['drive_id']=f['id']; r['modified']=f['modifiedTime']; res.append(r)
errs+=[(x['name'],'khong doc duoc cau nao') for x in res if not [q for q in x['questions'] if q['group']!='BỎ']]
if errs: sys.exit('DUNG – file loi: %s' % errs)
VALID={'TRÙNG CB','BỎ','KHÔNG SỬA','SỬA Text','SỬA Hình ảnh/Audio','SỬA Text + Hình ảnh/Audio','MỚI','THAY DẠNG'}
bad=[(r['name'],x['comp'],x['stt']) for r in res for x in r['questions'] if x['group'] not in VALID]
if bad: sys.exit('DUNG – cau chua phan loai: %s' % bad[:20])
for r in res:
    seen=collections.Counter(); stt_dup=[]
    for x in r['questions']:
        k=(x['comp'],x['stt'],x['group'] in('BỎ','TRÙNG CB')); seen[k]+=1
        x['qid']=f"{r.get('slot',r['name'])}|{x['comp']}|{x['stt']}|{'bo' if k[2] else ''}{seen[k]}"
        if seen[k]==2 and not k[2]: stt_dup.append(f"{x['comp']} STT {x['stt']}")
    r['stt_dup']=stt_dup
with open('g4_res.json','w',encoding='utf-8') as fh: json.dump(res,fh,ensure_ascii=False)
G=collections.Counter(); comps=collections.Counter()
for r in res:
    for x in r['questions']: G[x['group']]+=1; comps[x['comp']]+=1
print(G); print(comps)
