"""Kiem dem: phan tich 64 DOCX trong manifest thanh MOT run bat bien.

Usage: python run.py [--manifest g4.json] [--runs-dir runs] [--require-generation]
                     [--expect-marker-sha256 SHA --expect-manifest-digest SHA]   (pin do operator cap NGOAI run)
runs/ (0700) /<run_id>/ (0700)
  manifest.json   ban sao manifest da xac minh (id, version, sha256, size, generation)
  inputs/<sha256>.docx  BAN SAO DOC LAP (0600, ghi atomic + fsync) cua dung bytes da kiem sha256 va da phan tich;
                  khong hardlink/reflink nen sua file nguon sau run khong doi snapshot
  GENERATION.json ban sao DUNG bytes marker da kiem luc doc (chi khi manifest la generation)
  result.json     ... manifest_provenance {schema, generation, marker_sha256, privacy}: chi la nhat quan cuc bo;
                  nguon goc chi duoc xac thuc khi doi chieu pin ngoai (--expect-*) – run khong tu nhan 'verified'
  result.json     envelope: schema, run_id, manifest/code/git/config, 64 ket qua
  COMPLETE.json   ghi CUOI CUNG: run_id + manifest/result/env digest
That bai -> FAILED.json, khong co result/COMPLETE; cac run cu khong bi dong vao.
Sau do: python xl.py runs/<run_id> [out.xlsx]   (xl.py phan tich LAI tu inputs/ de doi chieu)
"""
import argparse, collections, datetime, hashlib, os, platform, sys, traceback, uuid
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # kd*.py canh script, khong phai thu muc hien hanh
import kd, kd_zip, kd_runner, kd_manifest as km

VALID = {'TRÙNG CB', 'BỎ', 'KHÔNG SỬA', 'SỬA Text', 'SỬA Hình ảnh/Audio', 'SỬA Text + Hình ảnh/Audio', 'MỚI', 'THAY DẠNG'}


def config():
    """cau hinh canonical; xl.py tinh lai va doi chieu (khong tin gia tri ghi trong run)"""
    import lxml
    return {'cutoff': kd.CUTOFF, 'expert_colors': sorted(kd.EXPERT), 'btv_colors': sorted(kd.BTV),
            'zip_limits': kd_zip.limits(), 'resource_limits': kd_runner.resource_limits(), 'hk_rules': km.HK_RULES_VERSION,
            'tool_versions': {'python': platform.python_version(), 'lxml': lxml.__version__}}


def manifest_copy(entries):
    return [{k: e[k] for k in km.FIELDS + km.OPTIONAL_FIELDS + (km.VERSION_FIELD,) if k in e} for e in entries]


def input_name(e):
    return e['sha256'] + '.docx'


def build_result(e, analysis):
    r = dict(analysis)
    r.update(file=e['name'], path=e['path'], name=e['name'], slot=e['slot'], drive_id=e['id'],
             sha256=e['sha256'], modified=e['modifiedTime'])
    return r


def assign_qids(r):
    seen = collections.Counter(); stt_dup = []
    for x in r['questions']:
        k = (x['comp'], x['stt'], x['group'] in ('BỎ', 'TRÙNG CB')); seen[k] += 1
        x['qid'] = f"{r['slot']}|{x['comp']}|{x['stt']}|{'bo' if k[2] else ''}{seen[k]}"
        if seen[k] == 2 and not k[2]: stt_dup.append(f"{x['comp']} STT {x['stt']}")
    r['stt_dup'] = stt_dup


def finalize(res):
    """kiem tra + gan qid. Cung mot ham cho run.py (san xuat) va xl.py (doi chieu)."""
    errs = [f"{x['slot']} {x['name']}: không đọc được câu nào" for x in res if not [q for q in x['questions'] if q['group'] != 'BỎ']]
    bad = [(r['slot'], x['comp'], x['stt'], x['group']) for r in res for x in r['questions'] if x['group'] not in VALID]
    if bad: errs.append(f'câu chưa phân loại: {bad[:20]}')
    for r in res:
        n_live = sum(1 for x in r['questions'] if x['group'] != 'BỎ')
        if sum(t['counted'] for t in r['tables']) != n_live:
            errs.append(f"{r['slot']}: tổng 'đếm' của các bảng ≠ số câu không BỎ")
    if errs: raise km.ManifestError(errs)
    for r in res: assign_qids(r)
    qids = [x['qid'] for r in res for x in r['questions']]
    if len(qids) != len(set(qids)): raise km.ManifestError('qid trùng')
    return res


def order(entries):
    return sorted(entries, key=lambda e: km.slot_meta(e['slot'], km.hk_from_path(e['path']))[3])


def pin_input(e, data, inputs):
    """Ghi ĐÚNG bytes đã qua km.snapshot (size + sha256) thành bản sao độc lập: mkstemp 0600 -> fsync -> replace ->
    fsync thư mục. Không hardlink/reflink và không đọc lại file nguồn (nguồn đổi sau khi đọc không ảnh hưởng)."""
    if hashlib.sha256(data).hexdigest() != e['sha256'] or len(data) != e['size']:
        raise km.ManifestError(f"{e['slot']}: bytes cần ghim ≠ sha256/size manifest")
    km.atomic_write_bytes(os.path.join(inputs, input_name(e)), bytes(data))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', default='g4.json')
    ap.add_argument('--runs-dir', default='runs')
    ap.add_argument('--require-generation', action='store_true',
                    help='từ chối manifest legacy (không có generation)')
    ap.add_argument('--expect-marker-sha256', help='SHA256 của GENERATION.json do operator/controller độc lập cấp (ngoài run)')
    ap.add_argument('--expect-manifest-digest', help='manifest digest do operator/controller độc lập cấp (ngoài run)')
    a = ap.parse_args(argv)
    run_id = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
    run_dir = os.path.join(a.runs_dir, run_id)
    try:
        km.private_dir(a.runs_dir)                       # 0700 ngay khi tao; da co -> phai la 0700 cua chinh UID
        km.private_dir(run_dir, new=True)                # thu muc rieng theo run_id (khong dung lai)
        km.private_dir(os.path.join(run_dir, 'inputs'), new=True)
    except (OSError, km.ManifestError) as x:
        print(f'DỪNG – không tạo được thư mục run riêng: {x}', file=sys.stderr)
        return 2
    try:
        entries, prov, marker = km.load_manifest(a.manifest, with_provenance=True)
        pinned = a.expect_marker_sha256 is not None or a.expect_manifest_digest is not None
        if (a.require_generation or pinned) and prov['schema'] != 'generation':
            raise km.ManifestError(f'manifest {prov["schema"]}: cần generation v2 có version Drive (--require-generation/--expect-*); '
                                   'listing cũ -> chạy lại gd.py rồi dl.py, không tự điền version')
        if pinned and (a.expect_marker_sha256 != prov['marker_sha256'] or a.expect_manifest_digest != km.canonical_digest(entries)):
            raise km.ManifestError('marker/manifest không khớp pin ngoài do operator cấp (cần cả --expect-marker-sha256 và '
                                   '--expect-manifest-digest) – dừng trước phân tích')
        if marker is not None:
            km.atomic_write_bytes(os.path.join(run_dir, km.GEN_MARKER), marker)   # bản sao đúng bytes marker đã kiểm
        km.atomic_write_json(os.path.join(run_dir, 'manifest.json'), manifest_copy(entries))
        res, errs = [], []
        for e in order(entries):
            try:
                data = km.snapshot(e, private=prov['schema'] != 'legacy')   # 1 lan, FD O_NOFOLLOW, khop size + sha256
                pin_input(e, data, os.path.join(run_dir, 'inputs'))
                res.append(build_result(e, kd_runner.analyze_isolated(data)))   # tien trinh rieng, timeout/bo nho
            except Exception as x:
                errs.append(f"{e['slot']} {e['name']}: {x}")
        if errs: raise km.ManifestError(errs)
        finalize(res)
        git_rev, git_dirty = km.git_provenance()
        env = {'schema': km.SCHEMA, 'status': 'complete', 'run_id': run_id,
               'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
               'manifest_digest': km.canonical_digest(entries), 'manifest_provenance': prov, 'code_sha': km.code_sha(),
               'git_revision': git_rev, 'git_dirty': git_dirty, 'config': config(), 'n_files': len(res), 'results': res}
        km.atomic_write_json(os.path.join(run_dir, 'result.json'), env)
        km.atomic_write_json(os.path.join(run_dir, 'COMPLETE.json'),
                             {'run_id': run_id, 'manifest_digest': env['manifest_digest'],
                              'result_digest': km.result_digest(env), 'env_digest': km.env_digest(env)})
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
