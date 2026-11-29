import json,sys,collections
sys.path.insert(0,'.')
from kd import analyze
keep=json.load(open('g4.json')); res=[]; errs=[]
for f in keep:
    try: r=analyze(f['local'])
    except Exception as e: errs.append((f['name'],repr(e))); continue
    r['path']=f['path']; r['name']=f['name']; r['slot']=f.get('slot'); r['drive_id']=f['id']; r['modified']=f['modifiedTime']; res.append(r)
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
json.dump(res,open('g4_res.json','w'),ensure_ascii=False)
G=collections.Counter(); comps=collections.Counter()
for r in res:
    for x in r['questions']: G[x['group']]+=1; comps[x['comp']]+=1
    if not r['questions']: print('EMPTY',r['name'])
print(G); print(comps)
