"""Kiem dem: phan tich 64 DOCX trong manifest thanh MOT ket qua gan voi run_id.

Usage: python run.py [--manifest g4.json] [--runs-dir runs]
-> runs/<run_id>/manifest.json + result.json (result chi ghi khi thanh cong, atomic, ghi cuoi cung)
   that bai -> runs/<run_id>/FAILED.json, KHONG co result.json; cac run cu khong bi dong vao.
Sau do: python xl.py runs/<run_id> [out.xlsx]
"""
import argparse, collections, datetime, os, sys, traceback, uuid
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # kd*.py canh script, khong phai thu muc hien hanh
import kd, kd_zip, kd_manifest as km

VALID = {'TRÙNG CB', 'BỎ', 'KHÔNG SỬA', 'SỬA Text', 'SỬA Hình ảnh/Audio', 'SỬA Text + Hình ảnh/Audio', 'MỚI', 'THAY DẠNG'}


def config():
    return {'cutoff': kd.CUTOFF, 'zip_limits': kd_zip.limits(), 'expert_colors': sorted(kd.EXPERT), 'btv_colors': sorted(kd.BTV)}


def assign_qids(r):
    seen = collections.Counter(); stt_dup = []
    for x in r['questions']:
        k = (x['comp'], x['stt'], x['group'] in ('BỎ', 'TRÙNG CB')); seen[k] += 1
        x['qid'] = f"{r['slot']}|{x['comp']}|{x['stt']}|{'bo' if k[2] else ''}{seen[k]}"
        if seen[k] == 2 and not k[2]: stt_dup.append(f"{x['comp']} STT {x['stt']}")
    r['stt_dup'] = stt_dup


def analyze_all(entries):
    res, errs = [], []
    for e in sorted(entries, key=lambda e: km.slot_meta(e['slot'], km.hk_from_path(e['path']))[3]):
        try:
            data = km.snapshot(e)            # bytes doc 1 lan, da khop size + sha256 manifest
            r = kd.analyze(data)             # phan tich DUNG snapshot do, khong mo lai duong dan
        except Exception as x:
            errs.append(f"{e['slot']} {e['name']}: {x}"); continue
        r.update(file=e['name'], path=e['path'], name=e['name'], slot=e['slot'], drive_id=e['id'],
                 sha256=e['sha256'], modified=e['modifiedTime'])
        res.append(r)
    errs += [f"{x['slot']} {x['name']}: không đọc được câu nào" for x in res if not [q for q in x['questions'] if q['group'] != 'BỎ']]
    bad = [(r['slot'], x['comp'], x['stt'], x['group']) for r in res for x in r['questions'] if x['group'] not in VALID]
    if bad: errs.append(f'câu chưa phân loại: {bad[:20]}')
    if errs: raise km.ManifestError(errs)
    for r in res: assign_qids(r)
    qids = [x['qid'] for r in res for x in r['questions']]
    if len(qids) != len(set(qids)): raise km.ManifestError('qid trùng')
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', default='g4.json')
    ap.add_argument('--runs-dir', default='runs')
    a = ap.parse_args(argv)
    run_id = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
    run_dir = os.path.join(a.runs_dir, run_id)
    os.makedirs(run_dir)                         # thu muc rieng theo run_id (exist_ok=False)
    try:
        entries = km.load_manifest(a.manifest)
        km.atomic_write_json(os.path.join(run_dir, 'manifest.json'), [{k: e[k] for k in km.FIELDS} for e in entries])
        res = analyze_all(entries)
        env = {'schema': km.SCHEMA, 'status': 'complete', 'run_id': run_id,
               'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
               'manifest_digest': km.canonical_digest(entries), 'code_sha': km.code_sha(), 'config': config(),
               'n_files': len(res), 'results': res}
        km.atomic_write_json(os.path.join(run_dir, 'result.json'), env)
    except Exception as x:
        km.atomic_write_json(os.path.join(run_dir, 'FAILED.json'),
                             {'run_id': run_id, 'error': str(x), 'type': type(x).__name__, 'trace': traceback.format_exc()[-4000:]})
        print(f'DỪNG – run {run_id} thất bại: {x}', file=sys.stderr)
        return 2
    print(run_dir)
    print(dict(collections.Counter(x['group'] for r in res for x in r['questions'])))
    return 0


if __name__ == '__main__':
    sys.exit(main())
