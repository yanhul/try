"""Kiem dem -> Excel. Chi doc MOT run bat bien da hoan tat va XAC MINH DOC LAP.

Usage: python xl.py RUN_DIR [OUT.xlsx] [--expect-marker-sha256 SHA --expect-manifest-digest SHA]
       (mac dinh RUN_DIR/KiemDem_GS4.xlsx)
Hai muc tach biet, ghi ro trong sheet Run:
 (a) local integrity: run hoan tat, bytes ghim trong inputs/ + phan tich lai cho dung result; ban sao GENERATION.json
     trong run dung sha/schema/gen_id/digest/64 muc cua manifest. Day CHI la nhat quan cuc bo (self-hash cung run).
 (b) source lineage: chi khi operator/controller DOC LAP cap pin (marker sha256 + manifest digest) ghi lai ngoai run
     luc dl.py tao generation. Khong co pin -> "STAGING – nguon goc chua xac thuc"; legacy khong bao gio duoc nang cap.
     Pin khop chi co gia tri ngang voi noi luu pin (ngoai quyen ghi cua UID chay pipeline). Khong co pin tin cay -> HOLD.
Tu choi (khong tao/khong ghi de workbook) neu: thieu COMPLETE.json hoac co FAILED.json; schema result/marker
khong dung chinh xac; run_id sai; digest manifest/result/env khong khop marker; code_sha, git revision,
config/phien ban cong cu cua run khac gia tri TINH LAI hien tai; n_files/64 slot/id/hash sai; inputs/<sha>.docx
khong khop sha256; hoac PHAN TICH LAI tu inputs (cung code) cho ket qua khac result.json.
Mo hinh de doa: chong sua/tron/thieu ket qua va self-hash tinh lai (vi phan tich lai tu bytes da ghim).
KHONG chong duoc ke co quyen ghi sua dong thoi ca inputs + manifest + result thanh mot run "hop le" cua
du lieu gia: viec do chi phat hien duoc bang doi chieu Drive (md5/modifiedTime) hoac chu ky ngoai repo.
Ghi Excel: file tam cung thu muc -> fsync -> os.replace -> fsync thu muc.
"""
import json,os,sys,collections,tempfile
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import kd_manifest as km
from openpyxl import Workbook
from openpyxl.styles import Font,PatternFill,Alignment
from openpyxl.utils import get_column_letter
SUA=['SỬA Text','SỬA Hình ảnh/Audio','SỬA Text + Hình ảnh/Audio','MỚI','THAY DẠNG']
VALID=set(SUA)|{'KHÔNG SỬA','BỎ','TRÙNG CB'}
def stop(msg):
    print('DỪNG – '+msg,file=sys.stderr); sys.exit(2)
import argparse,hashlib
_ap=argparse.ArgumentParser(prog='xl.py')
_ap.add_argument('run_dir'); _ap.add_argument('out',nargs='?')
_ap.add_argument('--expect-marker-sha256'); _ap.add_argument('--expect-manifest-digest')
if len(sys.argv)<2: stop('cần RUN_DIR (python xl.py runs/<run_id> [out.xlsx])')
A=_ap.parse_args()
RUN=os.path.abspath(A.run_dir); OUT=A.out or os.path.join(RUN,'KiemDem_GS4.xlsx')
if os.path.exists(os.path.join(RUN,'FAILED.json')): stop(f'run {os.path.basename(RUN)} đã thất bại (FAILED.json)')
JSON_MAX=256*1024*1024
def _run_read(parts,name,limit):
    # neo tai thu muc run (operator chon): openat O_NOFOLLOW tung thanh phan, file doc qua FD (O_NONBLOCK, fstat truoc khi doc)
    a=km.Anchored(RUN,parts,'thư mục run')
    try:
        km.check_private(a.base_stat,'thư mục run','dir')
        for st in a.stats: km.check_private(st,'inputs/ của run','dir')
        return a.read(name,f'{"/".join(parts+[name])} của run',limit)
    finally: a.close()
def private_json(name): return km.strict_json(_run_read([],name,JSON_MAX),f'{name} của run')
try:
    km.lstat_private(RUN,'thư mục run','dir'); km.lstat_private(os.path.join(RUN,'inputs'),'inputs/ của run','dir')
    env=private_json('result.json'); man=private_json('manifest.json')
except km.ManifestError as e: stop('run không riêng tư/không đọc an toàn được: '+str(e))
except (OSError,ValueError) as e: stop(f'không đọc được result/manifest của run: {e}')
if not isinstance(env,dict) or env.get('schema')!=km.SCHEMA: stop('schema result sai')
if env.get('status')!='complete': stop(f'status run = {env.get("status")!r}, cần complete')
if env.get('run_id')!=os.path.basename(RUN): stop(f'run_id trong result ({env.get("run_id")}) ≠ thư mục run ({os.path.basename(RUN)})')
try: man=km.validate(man,check_files=False)
except km.ManifestError as e: stop('manifest của run không hợp lệ: '+str(e))
if km.canonical_digest(man)!=env.get('manifest_digest'): stop('manifest không khớp manifest_digest của result (trộn run?)')
res=env.get('results')
if not isinstance(res,list) or len(res)!=64: stop(f'result có {len(res) if isinstance(res,list) else "?"} file, cần đúng 64 slot')
by_slot={e['slot']:e for e in man}
if sorted(r.get('slot') for r in res)!=sorted(by_slot): stop('tập slot của result ≠ 64 slot của manifest')
for r in res:
    e=by_slot[r['slot']]
    if r.get('drive_id')!=e['id'] or r.get('sha256')!=e['sha256'] or r.get('name')!=e['name'] or r.get('path')!=e['path']:
        stop(f'{r["slot"]}: id/sha256/tên/đường dẫn trong result ≠ manifest')
bad=[(r['slot'],x.get('qid'),x.get('group')) for r in res for x in r['questions'] if x.get('group') not in VALID]
if bad: stop(f'phân loại (group) lạ: {bad[:5]}')
_q=[x.get('qid') for r in res for x in r['questions']]
if None in _q or len(_q)!=len(set(_q)): stop('qid thiếu/trùng (ID câu)')
# --- run bat bien: marker, schema chinh xac, provenance TINH LAI, inputs ghim, phan tich lai ---
import run as producer, kd_runner
try: marker=private_json('COMPLETE.json')
except (km.ManifestError,OSError,ValueError) as e: stop(f'thiếu/hỏng COMPLETE.json (run chưa hoàn tất): {e}')
if not isinstance(marker,dict) or set(marker)!=km.MARKER_KEYS or marker.get('run_id')!=env['run_id']: stop('COMPLETE.json sai schema/run_id')
if set(env)!=km.ENV_KEYS: stop(f'result.json sai schema (thừa {sorted(set(env)-km.ENV_KEYS)}, thiếu {sorted(km.ENV_KEYS-set(env))})')
if (marker['manifest_digest'],marker['result_digest'],marker['env_digest'])!=(env['manifest_digest'],km.result_digest(env),km.env_digest(env)):
    stop('COMPLETE.json không khớp digest manifest/result/env (bị sửa sau khi hoàn tất?)')
if env['n_files']!=64: stop(f'n_files = {env["n_files"]!r}, cần 64')
# --- (a) nhat quan cuc bo cua provenance: ban sao marker trong run phai khop manifest cua run ---
_prov=env['manifest_provenance']
_gens={e.get('generation') for e in man}
_mpath=os.path.join(RUN,km.GEN_MARKER)
if _prov==km.LEGACY_PROV and _gens=={None}:
    if os.path.lexists(_mpath): stop('run legacy nhưng có GENERATION.json (không được nâng cấp bằng sửa metadata)')
    LINEAGE='LEGACY – không có marker generation; nguồn gốc CHƯA xác thực (không dùng làm kết quả chính thức)'
elif (isinstance(_prov,dict) and set(_prov)==km.PROV_KEYS and _prov['schema'] in ('generation','generation-v1') and len(_gens)==1
      and _prov['generation']==next(iter(_gens)) and isinstance(_prov['generation'],str) and km.GEN_ID.fullmatch(_prov['generation'])
      and _prov['privacy'] in (km.PRIVACY,'posix-owner-only')):
    try:
        _raw=_run_read([],km.GEN_MARKER,km.MARKER_MAX)
        _sha,_schema,_pac=km.check_marker(_raw,_prov['generation'],man)
    except km.ManifestError as e: stop('bản sao marker generation trong run không hợp lệ: '+str(e))
    if _sha!=_prov['marker_sha256']: stop('bản sao GENERATION.json trong run ≠ marker_sha256 đã ghi lúc chạy')
    if km.PROV_SCHEMA[_schema]!=_prov['schema'] or _pac!=_prov['privacy_at_creation']:
        stop('schema/privacy_at_creation của marker trong run ≠ manifest_provenance')
    LINEAGE=('STAGING – chỉ nhất quán cục bộ (marker + bytes ghim + phân tích lại); nguồn gốc Drive CHƯA xác thực độc lập '
             '(cần --expect-marker-sha256/--expect-manifest-digest từ operator)')
else:
    stop(f'manifest_provenance sai/không khớp manifest của run: {_prov!r}')
# --- (b) nguon goc: CHI tu pin ngoai do operator cap, khong bao gio tu gia tri trong run ---
if A.expect_marker_sha256 is not None or A.expect_manifest_digest is not None:
    if _prov['schema']!='generation': stop(f'run {_prov["schema"]} (legacy hoặc generation v1 không bind version Drive): không thể đối chiếu pin nguồn gốc')
    if not (A.expect_marker_sha256 and A.expect_manifest_digest): stop('cần cả --expect-marker-sha256 và --expect-manifest-digest')
    if (A.expect_marker_sha256,A.expect_manifest_digest)!=(_prov['marker_sha256'],env['manifest_digest']):
        stop('marker/manifest của run KHÔNG khớp pin ngoài do operator cấp – từ chối')
    LINEAGE=(f'khớp pin ngoài do operator cấp (marker {A.expect_marker_sha256[:12]}…, manifest {A.expect_manifest_digest[:12]}…); '
             'chỉ có giá trị nếu pin được lưu ngoài quyền ghi của UID chạy pipeline')
PROV=LINEAGE
if env['code_sha']!=km.code_sha(): stop('code_sha của run ≠ mã nguồn hiện tại (tính lại, không tin khai báo)')
if (env['git_revision'],env['git_dirty'])!=km.git_provenance(): stop('git revision/dirty của run ≠ git hiện tại')
if env['config']!=json.loads(json.dumps(producer.config())): stop('config/phiên bản công cụ của run ≠ cấu hình hiện tại')
fresh={}
for e in producer.order(man):
    try: data=km.snapshot(dict(e,local_abs=os.path.join(RUN,'inputs',producer.input_name(e)),local_anchor=(RUN,['inputs'],producer.input_name(e))),private=True)
    except (OSError,km.ManifestError) as x: stop(f'inputs của run không khớp sha256/size manifest: {x}')
    try: fresh[e['slot']]=producer.build_result(e,kd_runner.analyze_isolated(data))
    except Exception as x: stop(f'phân tích lại {e["slot"]} lỗi: {x}')
try: producer.finalize(list(fresh.values()))
except km.ManifestError as x: stop('phân tích lại không qua kiểm tra: '+str(x))
canon=lambda o: json.dumps(o,ensure_ascii=False,sort_keys=True)
diff=[r.get('slot') for r in res if canon(r)!=canon(fresh.get(r.get('slot')))]
if diff: stop(f'result.json ≠ phân tích lại từ inputs ở slot {diff[:5]} (câu/qid/phân loại bị sửa?)')
META={s:km.slot_meta(s,km.hk_from_path(by_slot[s]['path'])) for s in by_slot}   # suy tu slot da xac minh
def meta(r): return META[r['slot']]
res.sort(key=lambda r:meta(r)[3])
wb=Workbook(); H=Font(bold=True,color='FFFFFF'); F=PatternFill('solid',fgColor='4F2A84')
def sheet(name,head,rows,w=None):
    ws=wb.create_sheet(name); ws.append(head)
    for c in ws[1]: c.font=H; c.fill=F; c.alignment=Alignment(wrap_text=True,vertical='center')
    for r in rows:
        ws.append(r)
        for c in ws[ws.max_row]:   # chu tu file Word bat dau bang '=' khong duoc thanh cong thuc Excel
            if isinstance(c.value,str) and c.value.startswith('='): c.data_type='s'
    ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
    for i,_ in enumerate(head,1): ws.column_dimensions[get_column_letter(i)].width=(w or {}).get(i,14)
    return ws
det=[]; agg=collections.defaultdict(collections.Counter)
for r in res:
    hk,unit,les,_=meta(r)
    for x in r['questions']:
        g=x['group']
        det.append([x.get('qid',''),hk,unit,les,x['comp'],x['stt'],g,x.get('ty_le_viet_moi'),x.get('ty_le_bi_xoa'),'; '.join(x['notes']),'; '.join(x['flags']),r['name']])
        for key in [('file',hk,unit,les,x['comp']),('lesson',hk,unit,les),('unit',hk,unit),('hk',hk),('all',)]:
            c=agg[key]
            if g=='BỎ': c['bo']+=1; continue
            if g=='TRÙNG CB': c['trung']+=1; continue
            c['tong']+=1
            if g in SUA: c['sua']+=1; c[g]+=1
            if 'BTV tự sửa' in x['notes']: c['btv']+=1
            if x['flags']: c['xm']+=1
HEAD=['(1) Tổng số câu','(2) Tổng câu sửa','(3) Chỉ sửa Text','(4) Chỉ sửa Hình/Audio','(5) Sửa Text + Hình/Audio','MỚI','THAY DẠNG','Câu bỏ (gạch)','NC trùng CB (không tính)','BTV tự sửa','Cần xác minh']
def vals(c): return [c['tong'],c['sua'],c['SỬA Text'],c['SỬA Hình ảnh/Audio'],c['SỬA Text + Hình ảnh/Audio'],c['MỚI'],c['THAY DẠNG'],c['bo'],c['trung'],c['btv'],c['xm']]
wb.remove(wb.active)
sheet('Theo Lesson',['HK','Unit','Lesson']+HEAD,[list(k[1:])+vals(c) for k,c in agg.items() if k[0]=='lesson'])
sheet('Theo Unit',['HK','Unit']+HEAD,[list(k[1:])+vals(c) for k,c in agg.items() if k[0]=='unit']+[[k[1],'TỔNG HK']+vals(c) for k,c in agg.items() if k[0]=='hk']+[['','TỔNG LỚP 4']+vals(agg[('all',)])])
sheet('Theo hợp phần',['HK','Unit','Lesson','Hợp phần']+HEAD,[list(k[1:])+vals(c) for k,c in agg.items() if k[0]=='file'])
sheet('Chi tiết',['ID câu','HK','Unit','Lesson','Hợp phần','STT','Phân loại','Tỷ lệ viết mới %','Tỷ lệ bị xóa %','Ghi chú','Cần xác minh','File'],det,{1:24,10:40,11:50,12:28})
chk=[]
for r in res:
    hk,unit,les,_=meta(r)
    for t in r['tables']:
        if t['expect'] and t['expect']!=t['counted']: chk.append([unit,les,t['comp'],t['expect'],t['counted'],'Số câu ghi ở tiêu đề khác số câu đếm được'])
    for n in r.get('file_notes',[]): chk.append([unit,les,'','','',n])
    for n in r.get('stt_dup',[]): chk.append([unit,les,n.split(' STT')[0],'','','STT trùng trong cùng hợp phần – nghi tách/gán sai bộ câu (CB/NC): '+n])
xm=[[q.get('qid',''),meta(r)[1],meta(r)[2],q['comp'],q['stt'],q['group'],fl] for r in res for q in r['questions'] for fl in q['flags']]
sheet('Cần xác minh',['ID câu','Unit','Lesson','Hợp phần','STT','Phân loại tạm','Lý do'],xm,{1:30,7:90})
sheet('Kiểm tra',['Unit','Lesson','Hợp phần','Số câu tiêu đề','Số câu đếm','Ghi chú'],chk,{6:90})
# bat bien (khong dung assert: python -O bo qua -> van luu file sai)
def must(ok,msg):
    if not ok: stop('sai bất biến: '+msg)
c=agg[('all',)]
must(c['sua']==sum(c[g] for g in SUA),'tong sua != tong cac loai sua')
nk=sum(1 for r in res for q in r['questions'] if q['group']=='KHÔNG SỬA')
must(c['tong']==c['sua']+nk,'tong != sua + khong sua')
must(sum(agg[k]['tong'] for k in agg if k[0]=='lesson')==c['tong'],'tong theo lesson != tong')
must(len({q['qid'] for r in res for q in r['questions']})==sum(len(r['questions']) for r in res),'ID cau trung')
print(dict(zip(HEAD,vals(c),strict=True)))
run=wb.create_sheet('Run',0)
for k,v in [('run_id',env['run_id']),('manifest_digest',env['manifest_digest']),('result_digest',marker['result_digest']),('env_digest',marker['env_digest']),('code_sha',env['code_sha']),('git_revision',env['git_revision']),('git_dirty',str(env['git_dirty'])),('local_integrity','đạt: inputs ghim + phân tích lại khớp result; marker copy khớp manifest' if _prov['schema']=='generation' else 'đạt: inputs ghim + phân tích lại khớp result'),('source_lineage',PROV),('generation',str(_prov['generation'])),('marker_sha256',str(_prov['marker_sha256'])),('privacy',str(_prov['privacy'] or km.PRIVACY)),('privacy_at_creation',str(_prov['privacy_at_creation'])),('drive_version_bound','có (generation v2)' if _prov['schema']=='generation' else 'KHÔNG – '+_prov['schema']+' (chỉ staging)'),('cutoff',env['config']['cutoff']),('config',json.dumps(env['config'],ensure_ascii=False,sort_keys=True)),('created_at',env['created_at'])]:
    run.append([k,v])
run['A1'].value,run['B1'].value='run_id',env['run_id']
fd,tmp=tempfile.mkstemp(prefix='.xl.',suffix='.xlsx',dir=os.path.dirname(os.path.abspath(OUT)))
os.close(fd)
try:
    wb.save(tmp)                                # chi luu sau khi qua het kiem tra; khong de file do dang
    with open(tmp,'rb+') as fh: os.fsync(fh.fileno())
    os.replace(tmp,OUT)
    if os.name=='posix':
        dfd=os.open(os.path.dirname(os.path.abspath(OUT)),os.O_RDONLY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
except BaseException:
    if os.path.exists(tmp): os.unlink(tmp)
    raise
for k in sorted(k for k in agg if k[0]=='hk'): print(k, vals(agg[k]))
print(len(chk))
print('source_lineage:',PROV)
