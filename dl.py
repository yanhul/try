"""Tai 64 DOCX Lop 4 tu Drive thanh mot GENERATION bat bien + con tro manifest g4.json.

Usage: python dl.py [--files files.json] [--out-dir g4] [--manifest g4.json]

Mo hinh (crash/ENOSPC/2 build dong thoi deu an toan):
  g4/generations/ (0700)            goc rieng; da co thi phai 0700 cua chinh UID (tool khong tu chmod thu muc co san)
  g4/generations/.tmp-<uuid>/ 0700  staging rieng cua build nay (0700 ngay khi tao)
  g4/generations/<gen_id>/ 0700     generation HOAN CHINH: 64 file 0400 + GENERATION.json 0400; khong bao gio ghi de
                                    GENERATION.json = {schema, generation, manifest_digest(entries CUOI), entries}
  g4.json (0600)                    CON TRO duy nhat: os.replace atomic, fsync file + thu muc, ghi SAU CUNG,
                                    chi sau khi km.verify_generation qua tren generation vua tao
Han tai (KD_DOWNLOAD_TIMEOUT, giay, huu han > 0): ap cho TOAN BO giao dich mot slot (metadata truoc, cache/tai,
metadata sau) chay trong TIEN TRINH CON; tien trinh cha giam sat, het han -> terminate/kill + reap, khong publish.
Tien trinh con chi gui ket qua nho (<4 KiB) qua pipe; bytes ghi vao staging, cha doc co gioi han va kiem lai.
POSIX: fork (fake Drive/closure trong test van dung duoc). Noi khong co fork (Windows): spawn, drive/fetch phai
pickle duoc (main() dung _GdDrive, tu import gd trong tien trinh con; credential khong qua CLI/log).
Manifest cu luon tro toi 64 bytes cu dung hash; manifest moi chi xuat hien khi generation moi day du.
Generation cu KHONG tu xoa (GC = hanh dong cua chu so huu; khong xoa generation dang duoc tro toi).
Kiem tra phien ban Drive (modifiedTime + md5Checksum neu Drive co) truoc va sau moi file.
"""
import argparse, datetime, hashlib, io, json, multiprocessing, os, re, shutil, stat, sys, time, uuid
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


META_FIELDS = 'id,mimeType,version,modifiedTime,md5Checksum,size'
MD5_RE = re.compile(r'[0-9a-f]{32}')
SIZE_RE = re.compile(r'[0-9]{1,15}')


def _drive_size(v, name):
    """size Drive v3 (int64 dạng chuỗi). Thiếu/bool/âm/0/sai dạng -> từ chối (không tin bytes thay cho metadata)."""
    if isinstance(v, bool) or v is None:
        raise km.ManifestError(f'{name}: Drive không trả size hợp lệ ({v!r}) – không xác minh được bytes DOCX')
    if isinstance(v, int):
        n = v
    elif isinstance(v, str) and SIZE_RE.fullmatch(v):
        n = int(v)
    else:
        raise km.ManifestError(f'{name}: size Drive sai dạng ({v!r})')
    if n <= 0:
        raise km.ManifestError(f'{name}: size Drive {n} không hợp lệ')
    return n


def version(drive, f):
    """Định danh phiên bản Drive của ĐÚNG file: (id, mimeType, version, modifiedTime, md5, size).
    version (int64, tăng theo mọi thay đổi phía server) bắt buộc: modifiedTime có thể bị set lại nên không đủ.
    Response id phải đúng fileId, mimeType đúng danh sách. DOCX nhị phân: bắt buộc size hợp lệ, md5 nếu có phải đúng dạng.
    Google Docs gốc (GDOC): Drive không có md5/size của bytes DOCX export -> (md5, size) = (None, None), không suy ra."""
    m = drive.files().get(fileId=f['id'], fields=META_FIELDS, supportsAllDrives=True).execute()
    name = f.get('name')
    if not isinstance(m, dict):
        raise km.ManifestError(f'{name}: metadata Drive không phải object')
    if m.get('id') != f['id']:
        raise km.ManifestError(f'{name}: Drive trả id {m.get("id")!r} ≠ fileId {f["id"]!r} – từ chối')
    if m.get('mimeType') != f['mimeType']:
        raise km.ManifestError(f'{name}: mimeType Drive {m.get("mimeType")!r} ≠ danh sách {f["mimeType"]!r}')
    mt = m.get('modifiedTime')
    if not isinstance(mt, str) or not mt:
        raise km.ManifestError(f'{name}: Drive không trả modifiedTime')
    ver = km.norm_version(m.get('version'), f'{name}: Drive')
    if f['mimeType'] == GDOC:
        return (f['id'], GDOC, ver, mt, None, None)
    md5 = m.get('md5Checksum')
    if md5 is not None and not (isinstance(md5, str) and MD5_RE.fullmatch(md5)):
        raise km.ManifestError(f'{name}: md5Checksum Drive sai dạng ({md5!r})')
    return (f['id'], f['mimeType'], ver, mt, md5, _drive_size(m.get('size'), name))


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


def _cached(prev, f, ver, md5, cap, mdir):
    for e in prev:
        if (e['id'] == f['id'] and e.get(km.VERSION_FIELD) == ver and e['modifiedTime'] == f['modifiedTime']
                and e.get('md5Checksum') == md5):          # generation v1 (khong version) KHONG bao gio trung cache
            try:
                with open(os.path.join(mdir, e['local']), 'rb') as fh:
                    data = fh.read(cap + 1)
            except OSError:
                return None
            if len(data) <= cap and hashlib.sha256(data).hexdigest() == e['sha256']:
                return data
    return None


_fsync_dir = km.fsync_dir
MSG_MAX = 3500                   # thong diep con -> cha nho hon PIPE_BUF: mot lan ghi, khong bi chan giua chung
ERRORS = {'ManifestError': km.ManifestError, 'DocxError': kd_zip.DocxError, 'RunnerError': kd_runner.RunnerError,
          'OSError': OSError, 'TimeoutError': TimeoutError, 'ValueError': ValueError}


class _GdDrive:
    """Drive client luoi: chi import gd (doc service account) ben trong tien trinh con tai."""
    def files(self):
        import gd
        return gd.S.files()


def _txn(drive, f, prev, cap, mdir, fetch):
    """Mot giao dich slot (chay trong tien trinh con): metadata truoc -> cache/tai -> kiem size/md5 -> metadata sau.
    Tra (version, md5, size Drive | None voi GDOC, nguon, bytes)."""
    before = version(drive, f)
    _id, _mime, ver, mt, md5, size = before
    if ver != km.norm_version(f.get('version'), f'{f["name"]}: listing'):
        raise km.ManifestError(f'{f["name"]}: Drive version {ver} ≠ listing {f.get("version")} – chạy lại gd.py')
    if mt != f['modifiedTime']:
        raise km.ManifestError(f'{f["name"]}: Drive modifiedTime {mt} ≠ danh sách {f["modifiedTime"]} – chạy lại gd.py')
    if size is not None and size > cap:
        raise kd_zip.DocxError(f'{f["name"]}: size Drive {size} > giới hạn docx {cap} – không tải')
    limit = size if size is not None else cap                # gioi han TRUOC khi ghi: khong nhan qua size Drive
    data, source = _cached(prev, f, ver, md5, limit, mdir), 'cache'
    if data is None:
        data, source = fetch(drive, f, limit), 'fetch'
    data = bytes(data)
    if len(data) > cap:
        raise kd_zip.DocxError(f'{f["name"]}: > giới hạn docx {cap}')
    if size is not None and len(data) != size:
        raise km.ManifestError(f'{f["name"]}: bytes tải/cache {len(data)} ≠ size Drive {size}')
    if md5 and hashlib.md5(data, usedforsecurity=False).hexdigest() != md5:
        raise km.ManifestError(f'{f["name"]}: md5 bytes tải về ≠ md5Checksum của Drive')
    if version(drive, f) != before:
        raise km.ManifestError(f'{f["name"]}: file trên Drive đổi trong lúc tải (id/version/size/md5/modifiedTime) – dừng, không publish')
    return ver, md5, size, source, data


def _send(conn, obj):
    b = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    if len(b) > MSG_MAX:
        b = json.dumps({'ok': False, 'type': 'RunnerError', 'msg': 'thông điệp tiến trình tải quá dài'}).encode('utf-8')
    conn.send_bytes(b)


def _worker(conn, drive, fetch, prev, cap, mdir, tmp):
    """Tien trinh con: nhan tung slot, ghi bytes vao staging (0600, O_EXCL), tra metadata nho."""
    while True:
        try:
            msg = json.loads(conn.recv_bytes(MSG_MAX).decode('utf-8'))
        except (EOFError, OSError):
            return
        if msg.get('op') != 'slot':
            return
        f = msg['file']
        try:
            ver, md5, dsize, source, data = _txn(drive, f, prev, cap, mdir, fetch)
            fd = os.open(os.path.join(tmp, '.part-' + f['id']), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
            with os.fdopen(fd, 'wb') as fh:
                fh.write(data); fh.flush(); os.fsync(fh.fileno())
            _send(conn, {'ok': True, 'id': f['id'], 'version': ver, 'md5': md5, 'drive_size': dsize, 'source': source, 'size': len(data),
                         'sha256': hashlib.sha256(data).hexdigest()})
        except BaseException as x:                       # moi loi -> bao ve cha, cha quyet dinh dung
            kind = next((k for k, c in ERRORS.items() if type(x) is c), None) or ('OSError' if isinstance(x, OSError) else None)
            _send(conn, {'ok': False, 'type': kind or 'RunnerError', 'msg': (str(x) if kind else f'{type(x).__name__}: {x}')[:1500]})


def _context():
    methods = multiprocessing.get_all_start_methods()
    return multiprocessing.get_context('fork' if 'fork' in methods else 'spawn')


class _Supervisor:
    """Cha giam sat mot tien trinh con tai; moi slot co han wall-clock rieng; het han -> kill + reap."""
    def __init__(self, drive, fetch, prev, cap, mdir, tmp):
        ctx = _context()
        self.conn, child = ctx.Pipe()
        self.proc = ctx.Process(target=_worker, args=(child, drive, fetch, prev, cap, mdir, tmp), daemon=True)
        self.proc.start()
        child.close()

    def slot(self, f, timeout):
        end = time.monotonic() + timeout
        try:
            self.conn.send_bytes(json.dumps({'op': 'slot', 'file': f}, ensure_ascii=False).encode('utf-8'))
            ready = self.conn.poll(max(0.0, end - time.monotonic()))
            msg = json.loads(self.conn.recv_bytes(MSG_MAX).decode('utf-8')) if ready else None
        except (EOFError, OSError, ValueError) as x:
            self.close()
            raise kd_runner.RunnerError(f'{f["name"]}: tiến trình tải dừng bất thường ({type(x).__name__}) – không publish') from None
        if msg is None or time.monotonic() > end:
            self.close()
            raise kd_runner.RunnerError(f'{f["name"]}: giao dịch tải (metadata + tải + metadata) vượt hạn KD_DOWNLOAD_TIMEOUT='
                                        f'{timeout}s – đã dừng tiến trình con, không publish')
        if not msg.get('ok'):
            raise ERRORS.get(msg.get('type'), kd_runner.RunnerError)(msg.get('msg', 'lỗi tải'))
        if msg.get('id') != f['id']:
            self.close()
            raise kd_runner.RunnerError(f'{f["name"]}: tiến trình tải trả kết quả sai slot')
        return msg

    def close(self):
        p = self.proc
        if p.is_alive():
            try: self.conn.send_bytes(b'{"op":"stop"}')
            except OSError: pass
            p.join(0.5)
        if p.is_alive():
            p.terminate(); p.join(2)
        if p.is_alive():
            p.kill(); p.join()
        else:
            p.join()
        self.conn.close()


def _write_private(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
    with os.fdopen(fd, 'wb') as fh:
        fh.write(data); fh.flush(); os.fsync(fh.fileno())


def build(drive, fs, out_dir='g4', manifest='g4.json', fetch=fetch_bytes, report=None):
    """report (tuy chon): list nhan (drive_id, 'cache'|'fetch') cho tung slot, ghi o tien trinh cha."""
    lim = kd_zip.limits()
    timeout = kd_runner.resource_limits()['download_timeout']        # huu han > 0, kiem truoc khi lam gi
    keep, skip = plan(fs)
    print('keep', len(keep), 'skip', len(skip))
    for f in keep:
        if not isinstance(f.get('id'), str) or not SAFE_ID.fullmatch(f['id']):
            raise km.ManifestError(f'Drive id không hợp lệ (chống path traversal): {f.get("id")!r}')
        km.norm_version(f.get('version'), f'{f.get("name")}: listing')      # listing cu/thieu version: dung truoc khi tai
    if not os.path.isdir(out_dir):                     # thu muc moi cua tool: 0700; thu muc co san: giu nguyen
        os.makedirs(os.path.dirname(os.path.abspath(out_dir)), exist_ok=True)
        km.private_dir(out_dir)
    gens = km.private_dir(os.path.join(out_dir, 'generations'))
    mdir = os.path.dirname(os.path.abspath(manifest))
    rel = os.path.relpath(os.path.abspath(out_dir), mdir)
    if os.path.isabs(rel) or rel == os.pardir or rel.startswith(os.pardir + os.sep):
        raise km.ManifestError('out_dir phải nằm dưới thư mục chứa manifest (neo đường dẫn khi đọc)')
    prev = _current(manifest)
    gen_id = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:12]
    tmp = km.private_dir(os.path.join(gens, '.tmp-' + uuid.uuid4().hex), new=True)
    sup = None
    try:
        sup = _Supervisor(drive, fetch, prev, lim['docx'], mdir, tmp)
        entries = []
        for f in keep:
            msg = sup.slot(f, timeout)
            part = os.path.join(tmp, '.part-' + f['id'])
            with open(part, 'rb') as fh:
                data = fh.read(lim['docx'] + 1)
            os.unlink(part)
            if len(data) > lim['docx'] or len(data) != msg['size'] or hashlib.sha256(data).hexdigest() != msg['sha256']:
                raise kd_zip.DocxError(f'{f["name"]}: bytes staging ≠ kết quả tiến trình tải (size/sha256)')
            if msg['drive_size'] is not None and len(data) != msg['drive_size']:
                raise km.ManifestError(f'{f["name"]}: bytes {len(data)} ≠ size Drive {msg["drive_size"]}')
            if msg['md5'] and hashlib.md5(data, usedforsecurity=False).hexdigest() != msg['md5']:
                raise km.ManifestError(f'{f["name"]}: md5 bytes tải về ≠ md5Checksum của Drive')
            kd_zip.read_docx(data, limits=lim)              # kiem toan bo archive 1 lan (CRC, gioi han)
            _write_private(os.path.join(tmp, f['id'] + '.docx'), data)
            entries.append(dict(id=f['id'], name=f['name'], path=f['path'], mimeType=f['mimeType'], modifiedTime=f['modifiedTime'],
                                version=msg['version'], md5Checksum=msg['md5'], slot=km.slot_from_name(f['name']), sha256=hashlib.sha256(data).hexdigest(),
                                size=len(data)))
            if report is not None: report.append((f['id'], msg['source']))
        sup.close(); sup = None
        km.validate([dict(e, local=os.path.join(tmp, e['id'] + '.docx')) for e in entries], check_files=True)
        gen_dir = os.path.join(gens, gen_id)
        for e in entries:                                   # metadata CUOI truoc khi tinh digest marker
            e['generation'] = gen_id
            e['local'] = os.path.relpath(os.path.abspath(os.path.join(gen_dir, e['id'] + '.docx')), mdir)
        marker = {'schema': km.GEN_SCHEMA, 'generation': gen_id, 'manifest_digest': km.canonical_digest(entries),
                  'privacy_at_creation': km.PRIVACY,
                  'entries': [{'id': e['id'], 'slot': e['slot'], 'sha256': e['sha256'], 'size': e['size'], 'file': e['id'] + '.docx',
                               km.VERSION_FIELD: e[km.VERSION_FIELD]} for e in entries]}
        _write_private(os.path.join(tmp, km.GEN_MARKER), json.dumps(marker, ensure_ascii=False).encode('utf-8'))
        for name in os.listdir(tmp):
            os.chmod(os.path.join(tmp, name), stat.S_IRUSR)
        _fsync_dir(tmp)
        os.rename(tmp, gen_dir)                              # generation hoan chinh xuat hien nguyen khoi
        _fsync_dir(gens)
        km.validate([dict(e) for e in entries], mdir, check_files=True)
        _prov, _raw = km.verify_generation([dict(e) for e in entries], mdir)    # kiem hop dong generation TRUOC khi tro con tro
        km.atomic_write_json(manifest, entries)              # con tro: ghi cuoi cung, atomic, 0600
        _fsync_dir(mdir)
        return entries
    finally:
        if sup is not None:
            sup.close()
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
    try:
        fs = km.strict_json(km.read_private(a.files, f'listing {a.files}', km.MANIFEST_MAX), 'listing')
        entries = build(_GdDrive(), fs, a.out_dir, a.manifest)
    except (km.ManifestError, kd_zip.DocxError, kd_runner.RunnerError, OSError) as x:
        print('DỪNG – ' + str(x), file=sys.stderr); return 2
    raw = km.read_private(os.path.join(a.out_dir, 'generations', entries[0]['generation'], km.GEN_MARKER), 'marker', km.MARKER_MAX)
    print(len(entries), 'file ->', a.manifest, 'generation', entries[0]['generation'])
    # PIN cho duong chinh thuc: operator/controller doc lap GHI LAI 2 gia tri nay ngoai may/UID chay pipeline,
    # roi truyen vao run.py/xl.py --expect-marker-sha256 / --expect-manifest-digest. Tu run khong the tu xac thuc.
    print('marker_sha256', hashlib.sha256(raw).hexdigest())
    print('manifest_digest', km.canonical_digest(entries))
    return 0


if __name__ == '__main__':
    sys.exit(main())
