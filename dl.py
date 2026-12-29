"""Tai 64 DOCX Lop 4 tu Drive -> g4/ + manifest g4.json (dung chung validator voi run.py/xl.py).

Usage: python dl.py [--files files.json] [--out-dir g4] [--manifest g4.json]
- Kiem tra phien ban Drive (modifiedTime/md5) TRUOC va SAU khi tai; doi giua chung -> dung.
- Moi file duoc kiem ZIP co gioi han (kd_zip) mot lan, tinh sha256 tren dung bytes do.
- Tai vao thu muc staging; chi khi DU 64 file hop le moi publish file -> meta -> manifest (cuoi cung).
"""
import argparse, hashlib, io, json, os, re, shutil, sys, uuid
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kd_zip, kd_manifest as km

GDOC = 'application/vnd.google-apps.document'
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'


def plan(fs):
    sel = [f for f in fs if '/LỚP 4/' in f['path'] and 'document' in f['mimeType']]
    keep, skip = [], []
    for f in sel:
        n = f['name']
        if re.search(r'kịch bản|kich ban|letswatch|let_s watch|_MH_|script|^KB ', n, re.I) or not re.search(r'polish', n, re.I):
            skip.append(f['path'])
        else:
            keep.append(f)
    return keep, skip


def version(drive, f):
    m = drive.files().get(fileId=f['id'], fields='id,modifiedTime,md5Checksum,size', supportsAllDrives=True).execute()
    return m.get('modifiedTime'), m.get('md5Checksum')


def fetch_bytes(drive, f, cap):
    from googleapiclient.http import MediaIoBaseDownload
    if f['mimeType'] == GDOC:
        req = drive.files().export_media(fileId=f['id'], mimeType=DOCX)
    else:
        req = drive.files().get_media(fileId=f['id'], supportsAllDrives=True)
    buf = io.BytesIO(); d = MediaIoBaseDownload(buf, req); done = False
    while not done:
        _, done = d.next_chunk()
        if buf.tell() > cap: raise kd_zip.DocxError(f'{f["name"]}: tải về > giới hạn docx {cap}')
    return buf.getvalue()


def _cached(final, metaf, f, cap):
    try:
        with open(metaf, encoding='utf-8') as fh: m = json.load(fh)
        if m.get('modifiedTime') != f['modifiedTime']: return None
        with open(final, 'rb') as fh: data = fh.read(cap + 1)
        return data if len(data) <= cap and hashlib.sha256(data).hexdigest() == m.get('sha256') else None
    except (OSError, ValueError):
        return None


def build(drive, fs, out_dir='g4', manifest='g4.json', fetch=fetch_bytes):
    lim = kd_zip.limits()
    keep, skip = plan(fs)
    print('keep', len(keep), 'skip', len(skip))
    os.makedirs(out_dir, exist_ok=True)
    staging = os.path.join(out_dir, '.staging-' + uuid.uuid4().hex)
    os.makedirs(staging)
    mdir = os.path.dirname(os.path.abspath(manifest))
    try:
        entries, staged = [], []
        for f in keep:
            before = version(drive, f)
            if before[0] != f['modifiedTime']:
                raise km.ManifestError(f'{f["name"]}: Drive modifiedTime {before[0]} ≠ danh sách {f["modifiedTime"]} – chạy lại gd.py')
            final = os.path.join(out_dir, f['id'] + '.docx')
            data = _cached(final, final + '.meta.json', f, lim['docx'])
            if data is None:
                data = fetch(drive, f, lim['docx'])
            if len(data) > lim['docx']:
                raise kd_zip.DocxError(f'{f["name"]}: > giới hạn docx {lim["docx"]}')
            kd_zip.read_docx(data, limits=lim)              # kiem toan bo archive 1 lan (CRC, gioi han)
            if version(drive, f) != before:
                raise km.ManifestError(f'{f["name"]}: file trên Drive đổi trong lúc tải – dừng, không publish')
            sp = os.path.join(staging, f['id'] + '.docx')
            with open(sp, 'wb') as fh: fh.write(data)
            e = dict(id=f['id'], name=f['name'], path=f['path'], mimeType=f['mimeType'], modifiedTime=f['modifiedTime'],
                     md5Checksum=before[1], slot=km.slot_from_name(f['name']), sha256=hashlib.sha256(data).hexdigest(),
                     size=len(data), local=os.path.relpath(os.path.abspath(final), mdir))
            entries.append(e); staged.append(dict(e, local=os.path.abspath(sp)))
        km.validate(staged, check_files=True)              # cung validator voi run.py/xl.py, tren bytes staging
        for e in entries:                                   # publish: file -> meta -> manifest (cuoi cung)
            final = os.path.join(mdir, e['local'])
            os.replace(os.path.join(staging, e['id'] + '.docx'), final)
            km.atomic_write_json(final + '.meta.json', {'modifiedTime': e['modifiedTime'], 'sha256': e['sha256']})
        km.atomic_write_json(manifest, entries)
        return entries
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--files', default='files.json')
    ap.add_argument('--out-dir', default='g4')
    ap.add_argument('--manifest', default='g4.json')
    a = ap.parse_args(argv)
    from gd import S
    with open(a.files, encoding='utf-8') as fh: fs = json.load(fh)
    try:
        entries = build(S, fs, a.out_dir, a.manifest)
    except (km.ManifestError, kd_zip.DocxError) as x:
        print('DỪNG – ' + str(x), file=sys.stderr); return 2
    print(len(entries), 'file ->', a.manifest)
    return 0


if __name__ == '__main__':
    sys.exit(main())
