"""Tai 64 DOCX Lop 4 tu Drive thanh mot GENERATION bat bien + con tro manifest g4.json.

Usage: python dl.py [--files files.json] [--out-dir g4] [--manifest g4.json]

Mo hinh (crash/ENOSPC/2 build dong thoi deu an toan):
  g4/generations/.tmp-<uuid>/       staging rieng cua build nay
  g4/generations/<gen_id>/          generation HOAN CHINH: 64 file (read-only) + GENERATION.json; khong bao gio ghi de
  g4.json                           CON TRO duy nhat: os.replace atomic, fsync file + thu muc, ghi SAU CUNG
Manifest cu luon tro toi 64 bytes cu dung hash; manifest moi chi xuat hien khi generation moi day du.
Generation cu KHONG tu xoa (GC = hanh dong cua chu so huu; khong xoa generation dang duoc tro toi).
Kiem tra phien ban Drive (modifiedTime + md5Checksum neu Drive co) truoc va sau moi file.
"""
import argparse, datetime, hashlib, io, json, os, re, shutil, stat, sys, time, uuid
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kd_zip, kd_manifest as km, kd_runner

GDOC = 'application/vnd.google-apps.document'
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
SAFE_ID = re.compile(r'[A-Za-z0-9_-]{1,200}')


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


class CappedWriter(io.RawIOBase):
    """File-like cho MediaIoBaseDownload: tu choi TRUOC khi ghi chunk vuot gioi han."""
    def __init__(self, cap):
        self.cap, self.buf = cap, io.BytesIO()

    def writable(self):
        return True

    def write(self, b):
        if self.buf.tell() + len(b) > self.cap:
            raise kd_zip.DocxError(f'tải về vượt giới hạn docx {self.cap}')
        return self.buf.write(b)

    def getvalue(self):
        return self.buf.getvalue()


def version(drive, f):
    m = drive.files().get(fileId=f['id'], fields='id,modifiedTime,md5Checksum,size', supportsAllDrives=True).execute()
    return m.get('modifiedTime'), m.get('md5Checksum')


def fetch_bytes(drive, f, cap):
    from googleapiclient.http import MediaIoBaseDownload
    if f['mimeType'] == GDOC:
        req = drive.files().export_media(fileId=f['id'], mimeType=DOCX)
    else:
        req = drive.files().get_media(fileId=f['id'], supportsAllDrives=True)
    out = CappedWriter(cap)
    d, done = MediaIoBaseDownload(out, req), False
    deadline = time.monotonic() + kd_runner.resource_limits()['download_timeout']
    while not done:
        if time.monotonic() > deadline:
            raise kd_runner.RunnerError(f'{f["name"]}: tải quá thời gian KD_DOWNLOAD_TIMEOUT')
        _, done = d.next_chunk()
    return out.getvalue()


def _current(manifest):
    """entries cua con tro hien tai (de dung cache), hoac [] neu khong doc/kiem duoc"""
    try:
        return km.load_manifest(manifest, check_files=False)
    except (OSError, ValueError, km.ManifestError):
        return []


def _cached(prev, f, md5, cap, mdir):
    for e in prev:
        if e['id'] == f['id'] and e['modifiedTime'] == f['modifiedTime'] and e.get('md5Checksum') == md5:
            try:
                with open(os.path.join(mdir, e['local']), 'rb') as fh:
                    data = fh.read(cap + 1)
            except OSError:
                return None
            if len(data) <= cap and hashlib.sha256(data).hexdigest() == e['sha256']:
                return data
    return None


def _fsync_dir(d):
    if os.name != 'posix': return
    fd = os.open(d, os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)


def build(drive, fs, out_dir='g4', manifest='g4.json', fetch=fetch_bytes):
    lim = kd_zip.limits()
    keep, skip = plan(fs)
    print('keep', len(keep), 'skip', len(skip))
    gens = os.path.join(out_dir, 'generations')
    os.makedirs(gens, exist_ok=True)
    mdir = os.path.dirname(os.path.abspath(manifest))
    prev = _current(manifest)
    tmp = os.path.join(gens, '.tmp-' + uuid.uuid4().hex)
    os.makedirs(tmp)
    try:
        entries = []
        for f in keep:
            if not isinstance(f.get('id'), str) or not SAFE_ID.fullmatch(f['id']):
                raise km.ManifestError(f'Drive id không hợp lệ (chống path traversal): {f.get("id")!r}')
            before = version(drive, f)
            if before[0] != f['modifiedTime']:
                raise km.ManifestError(f'{f["name"]}: Drive modifiedTime {before[0]} ≠ danh sách {f["modifiedTime"]} – chạy lại gd.py')
            data = _cached(prev, f, before[1], lim['docx'], mdir)
            if data is None:
                data = fetch(drive, f, lim['docx'])
            if len(data) > lim['docx']:
                raise kd_zip.DocxError(f'{f["name"]}: > giới hạn docx {lim["docx"]}')
            if before[1] and hashlib.md5(data, usedforsecurity=False).hexdigest() != before[1]:
                raise km.ManifestError(f'{f["name"]}: md5 bytes tải về ≠ md5Checksum của Drive')
            kd_zip.read_docx(data, limits=lim)              # kiem toan bo archive 1 lan (CRC, gioi han)
            if version(drive, f) != before:
                raise km.ManifestError(f'{f["name"]}: file trên Drive đổi trong lúc tải – dừng, không publish')
            with open(os.path.join(tmp, f['id'] + '.docx'), 'wb') as fh:
                fh.write(data); fh.flush(); os.fsync(fh.fileno())
            entries.append(dict(id=f['id'], name=f['name'], path=f['path'], mimeType=f['mimeType'], modifiedTime=f['modifiedTime'],
                                md5Checksum=before[1], slot=km.slot_from_name(f['name']), sha256=hashlib.sha256(data).hexdigest(),
                                size=len(data)))
        km.validate([dict(e, local=os.path.join(tmp, e['id'] + '.docx')) for e in entries], check_files=True)
        gen_id = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:12]
        with open(os.path.join(tmp, 'GENERATION.json'), 'w', encoding='utf-8') as fh:
            json.dump({'generation': gen_id, 'manifest_digest': km.canonical_digest(entries), 'entries': entries}, fh, ensure_ascii=False)
            fh.flush(); os.fsync(fh.fileno())
        for name in os.listdir(tmp):
            os.chmod(os.path.join(tmp, name), stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        _fsync_dir(tmp)
        gen_dir = os.path.join(gens, gen_id)
        os.rename(tmp, gen_dir)                              # generation hoan chinh xuat hien nguyen khoi
        _fsync_dir(gens)
        for e in entries:
            e['generation'] = gen_id
            e['local'] = os.path.relpath(os.path.abspath(os.path.join(gen_dir, e['id'] + '.docx')), mdir)
        km.atomic_write_json(manifest, entries)              # con tro: ghi cuoi cung, atomic
        _fsync_dir(mdir)
        return entries
    finally:
        if os.path.isdir(tmp):
            for name in os.listdir(tmp):
                try: os.chmod(os.path.join(tmp, name), stat.S_IWUSR | stat.S_IRUSR)
                except OSError: pass
            shutil.rmtree(tmp, ignore_errors=True)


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
    except (km.ManifestError, kd_zip.DocxError, kd_runner.RunnerError, OSError) as x:
        print('DỪNG – ' + str(x), file=sys.stderr); return 2
    print(len(entries), 'file ->', a.manifest, 'generation', entries[0]['generation'])
    return 0


if __name__ == '__main__':
    sys.exit(main())
