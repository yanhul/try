"""Shared integrity layer for the 64-DOCX kiem dem pipeline (dl.py -> run.py -> xl.py).

One validator for every stage: exact slot set, filename->slot, HK, unique Drive id / path /
resolved local file / inode, SHA-256 of the actual bytes, canonical manifest digest, code
digest, and atomic writes. Problems are collected and raised together (fail closed); nothing
here uses assert (python -O safe).
"""
import hashlib
import json
import os
import re
import stat
import tempfile

import kd_zip

EXPECTED_SLOTS = frozenset({f'U{u} L{l}' for u in range(1, 21) for l in (1, 2, 3)} | {f'R{i}' for i in range(1, 5)})
FIELDS = ('id', 'name', 'path', 'slot', 'local', 'modifiedTime', 'sha256', 'size')
OPTIONAL_FIELDS = ('md5Checksum', 'generation', 'mimeType')      # version metadata, carried and digested when present
DIGEST_FIELDS = ('id', 'name', 'path', 'slot', 'modifiedTime', 'sha256', 'size') + OPTIONAL_FIELDS
SCHEMA = 'kiemdem-result/1'
CODE_FILES = ('kd.py', 'kd_zip.py', 'kd_manifest.py', 'kd_runner.py', 'run.py', 'xl.py')
ENV_KEYS = frozenset({'schema', 'status', 'run_id', 'created_at', 'manifest_digest', 'manifest_provenance', 'code_sha',
                      'git_revision', 'git_dirty', 'config', 'n_files', 'results'})
VERSION_FIELD = 'version'    # Drive v3 files.version: int64 tăng theo MỌI thay đổi phía server (modifiedTime có thể bị set)
VERSION_RE = re.compile(r'[1-9][0-9]{0,18}')
GEN_SCHEMA_V1 = 'kiemdem-generation/1'      # cũ: không bind version Drive – chỉ đọc/staging, không chính thức
GEN_SCHEMA = 'kiemdem-generation/2'         # bind version Drive cho từng file + privacy lúc tạo
GEN_MARKER = 'GENERATION.json'
GEN_KEYS_V1 = frozenset({'schema', 'generation', 'manifest_digest', 'entries'})
GEN_KEYS = GEN_KEYS_V1 | {'privacy_at_creation'}
MANIFEST_MAX = 16 << 20
GEN_ID = re.compile(r'\d{8}T\d{6}Z-[0-9a-f]{12}')
MARKER_MAX = 1 << 20
MARKER_KEYS = frozenset({'run_id', 'manifest_digest', 'result_digest', 'env_digest'})
HERE = os.path.dirname(os.path.abspath(__file__))


class ManifestError(ValueError):
    def __init__(self, problems):
        self.problems = list(problems) if isinstance(problems, (list, tuple)) else [problems]
        super().__init__('; '.join(self.problems))


# Token rieng: chu cai khong dinh truoc bang chu/so, so khong dinh sau bang so (L10 khong bi doc thanh L1)
_TOK = re.compile(r'(?<![A-Za-z0-9])(U|L)(\d+)(?![0-9])')
_REV = re.compile(r'(?<![A-Za-z0-9])review[\s_-]*(\d+)(?![0-9])', re.I)


def slot_from_name(name):
    """Ten file -> slot, CHAT: dung 1 Unit + 1 Lesson, hoac dung 1 Review (khong kem U/L);
    khong so 0 dau, khong ngoai pham vi U1-20 L1-3 R1-4."""
    stem = re.sub(r'\.docx$', '', name, flags=re.I)
    toks = _TOK.findall(stem); revs = _REV.findall(stem)
    us = [n for k, n in toks if k == 'U']; ls = [n for k, n in toks if k == 'L']

    def num(raw, lo, hi, what):
        if raw.startswith('0') or not lo <= int(raw) <= hi:
            raise ManifestError(f'{name}: slot {what}{raw} ngoài phạm vi {lo}-{hi} hoặc có số 0 đầu')
        return int(raw)
    if revs:
        if len(revs) != 1 or us or ls:
            raise ManifestError(f'{name}: slot mơ hồ – nhiều/mâu thuẫn token Review/Unit/Lesson')
        return f'R{num(revs[0], 1, 4, "Review ")}'
    if len(us) != 1 or len(ls) != 1:
        raise ManifestError(f'{name}: cần đúng 1 token U và 1 token L (thấy U={us}, L={ls}) – không đọc được slot')
    return f'U{num(us[0], 1, 20, "U")} L{num(ls[0], 1, 3, "L")}'


# Quy tac HK (versioned). Xac nhan tren manifest that 2026-11-29: 32 file HK 1 / 32 file HK 2, khop 100%.
# Neu quy dinh nghiep vu doi, tang version va sua bang nay – khong tu suy dien.
HK_RULES_VERSION = 'gs4-hk-v1: HK1 = U1-U10 + R1-R2; HK2 = U11-U20 + R3-R4'


def expected_hk(slot):
    if slot.startswith('R'):
        return 'HK1' if int(slot[1:]) <= 2 else 'HK2'
    return 'HK1' if int(slot.split()[0][1:]) <= 10 else 'HK2'


def hk_from_path(path):
    hks = [h for h in ('1', '2') if re.search(rf'/HK {h}/', path)]
    if len(hks) != 1: raise ManifestError(f'không xác định được HK (thiếu hoặc mơ hồ) từ đường dẫn: {path}')
    return 'HK' + hks[0]


def slot_meta(slot, hk):
    """(hk, unit_label, lesson_label, sort_key) suy từ slot ĐÃ xác minh, không từ regex tên file"""
    if slot.startswith('R'):
        n = int(slot[1:]); return hk, f'Review {n}', '', (hk, 1, n, 0)
    u, l = slot.split()
    return hk, f'Unit {int(u[1:])}', l, (hk, 0, int(u[1:]), int(l[1:]))


def _digest_row(e):
    row = {k: e.get(k) for k in DIGEST_FIELDS}
    if VERSION_FIELD in e:                    # chỉ khi có: digest manifest cũ (không version) giữ nguyên, không phá evidence cũ
        row[VERSION_FIELD] = e[VERSION_FIELD]
    return row


def norm_version(v, what):
    """version Drive: chuỗi chữ số int64 hoặc int dương (không bool) -> chuỗi chuẩn; thiếu/sai -> ManifestError."""
    if isinstance(v, bool) or v is None:
        raise ManifestError(f'{what}: thiếu version Drive hợp lệ ({v!r}) – chạy lại gd.py lấy listing mới (không tự điền)')
    if isinstance(v, int):
        v = str(v) if v > 0 else ''
    if not isinstance(v, str) or not VERSION_RE.fullmatch(v) or int(v) > 2 ** 63 - 1:
        raise ManifestError(f'{what}: version Drive sai dạng ({v!r})')
    return v


def strict_json(raw, what):
    """JSON UTF-8, từ chối khoá trùng (không để bản ghi sau âm thầm đè bản ghi trước)."""
    def pairs(kv):
        d = {}
        for k, val in kv:
            if k in d: raise ManifestError(f'{what}: khoá JSON trùng {k!r}')
            d[k] = val
        return d
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs)
    except (UnicodeDecodeError, ValueError) as x:
        if isinstance(x, ManifestError): raise
        raise ManifestError(f'{what}: JSON không hợp lệ ({x})') from None


def canonical_digest(entries):
    rows = sorted((_digest_row(e) for e in entries), key=lambda e: str(e['slot']))
    blob = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(blob).hexdigest()


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def result_digest(env):
    return _digest(env.get('results'))


def env_digest(env):
    return _digest({k: v for k, v in env.items() if k != 'results'})


def git_provenance():
    """(HEAD revision, pipeline files dirty?) doc tu git – khong tin khai bao; (None, None) neu khong phai git checkout"""
    import subprocess
    try:
        rev = subprocess.run(['git', '-C', HERE, 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=30)
        if rev.returncode != 0: return None, None
        st = subprocess.run(['git', '-C', HERE, 'status', '--porcelain', '--', *CODE_FILES], capture_output=True, text=True, timeout=30)
        return rev.stdout.strip(), bool(st.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None, None


def code_sha():
    h = hashlib.sha256()
    for name in CODE_FILES:
        with open(os.path.join(HERE, name), 'rb') as fh:
            h.update(name.encode() + b'\0' + hashlib.sha256(fh.read()).digest())
    return h.hexdigest()


def validate(entries, base_dir='.', check_files=True):
    """Every problem is collected; raises ManifestError if any. Returns entries with 'local_abs'."""
    p = []
    if not isinstance(entries, list):
        raise ManifestError('manifest phải là list (schema)')
    good = []
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            p.append(f'mục {i}: không phải object (schema)'); continue
        miss = [k for k in FIELDS if k not in e]
        bad = [k for k in FIELDS if k in e and k != 'size' and not isinstance(e[k], str)]
        if 'size' in e and (not isinstance(e['size'], int) or isinstance(e['size'], bool) or e['size'] <= 0): bad.append('size')
        if 'sha256' in e and isinstance(e['sha256'], str) and not re.fullmatch(r'[0-9a-f]{64}', e['sha256']): bad.append('sha256')
        if VERSION_FIELD in e and not (isinstance(e[VERSION_FIELD], str) and VERSION_RE.fullmatch(e[VERSION_FIELD])): bad.append('version')
        if miss or bad:
            p.append(f'mục {i} ({e.get("name")}): thiếu {miss} / sai kiểu {sorted(set(bad))} (schema; cần sha256, size...)'); continue
        e.pop('local_anchor', None); e.pop('local_abs', None)    # chỉ do code đặt lúc đọc, không nhận từ file
        good.append(e)
    if len(entries) != 64: p.append(f'manifest có {len(entries)} mục, cần đúng 64 slot')
    slots = [e['slot'] for e in good]
    if set(slots) != EXPECTED_SLOTS or len(slots) != len(set(slots)):
        p.append(f'tập slot sai: thiếu {sorted(EXPECTED_SLOTS - set(slots))}, trùng {sorted({s for s in slots if slots.count(s) > 1})}, '
                 f'thừa {sorted(set(slots) - EXPECTED_SLOTS)}')
    for e in good:
        try:
            if slot_from_name(e['name']) != e['slot']:
                p.append(f'{e["name"]}: tên file ứng slot {slot_from_name(e["name"])} ≠ slot ghi {e["slot"]}')
        except ManifestError as x: p.extend(x.problems)
        try:
            hk = hk_from_path(e['path'])
            if e['slot'] in EXPECTED_SLOTS and hk != expected_hk(e['slot']):
                p.append(f'{e["name"]}: đường dẫn {hk} ≠ HK của slot {e["slot"]} ({expected_hk(e["slot"])}, {HK_RULES_VERSION})')
        except ManifestError as x: p.extend(x.problems)
    for key, label in (('id', 'Drive id'), ('path', 'path'), ('sha256', 'sha256')):
        seen = {}
        for e in good: seen.setdefault(e[key], []).append(e['slot'])
        for v, ss in seen.items():
            if len(ss) > 1:
                if key == 'sha256':
                    p.append(f'cùng nội dung (sha256 {v[:12]}…) ở nhiều id/slot {ss} – cần xác minh, không tự gộp/đếm trùng')
                else:
                    p.append(f'{label} trùng ở slot {ss}: {v}')
    if check_files:
        real, inode = {}, {}
        for e in good:
            loc = e['local'] if os.path.isabs(e['local']) else os.path.join(base_dir, e['local'])
            e['local_abs'] = loc
            try:
                st = os.stat(loc)
            except OSError as x:
                p.append(f'{e["slot"]}: không mở được local {e["local"]}: {x}'); continue
            if not os.path.isfile(loc):
                p.append(f'{e["slot"]}: local không phải file thường'); continue
            real.setdefault(os.path.realpath(loc), []).append(e['slot'])
            inode.setdefault((st.st_dev, st.st_ino), []).append(e['slot'])
            if st.st_size != e['size']:
                p.append(f'{e["slot"]}: kích thước thực {st.st_size} ≠ manifest {e["size"]} (sha256/bytes đã đổi)')
        for k, ss in real.items():
            if len(ss) > 1: p.append(f'local path trùng sau resolve (alias) ở slot {ss}: {k}')
        for _k, ss in inode.items():
            if len(ss) > 1 and len({os.path.realpath(e['local_abs']) for e in good if e['slot'] in ss}) > 1:
                p.append(f'hardlink alias (cùng inode) ở slot {ss}')
    if p: raise ManifestError(p)
    return good


POSIX = os.name == 'posix'
PRIVACY = 'posix-owner-only' if POSIX else 'UNKNOWN: không có bằng chứng ACL Windows – HOLD'
PROV_KEYS = frozenset({'schema', 'generation', 'marker_sha256', 'privacy', 'privacy_at_creation'})
LEGACY_PROV = {'schema': 'legacy', 'generation': None, 'marker_sha256': None, 'privacy': None, 'privacy_at_creation': None}
PROV_SCHEMA = {GEN_SCHEMA: 'generation', GEN_SCHEMA_V1: 'generation-v1'}
_O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_O_NONBLOCK = getattr(os, 'O_NONBLOCK', 0) if POSIX else 0      # FIFO/thiết bị không treo khi open; kiểm loại ngay trên FD
OPEN_FILE = os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | getattr(os, 'O_BINARY', 0)
OPEN_DIR = os.O_RDONLY | _O_NOFOLLOW | getattr(os, 'O_DIRECTORY', 0)
DIRFD = POSIX and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd


def _loc(e, base_dir):
    return e.get('local_abs') or (e['local'] if os.path.isabs(e['local']) else os.path.join(base_dir, e['local']))


def check_private(st, what, kind):
    """kind 'dir'|'file'. POSIX: chủ = UID hiện tại, không bit group/other, file không có hardlink thứ hai.
    Chỉ KIỂM – không chmod/xoá dữ liệu có sẵn. Windows: chỉ kiểm loại; quyền = UNKNOWN (PRIVACY)."""
    if (kind == 'dir' and not stat.S_ISDIR(st.st_mode)) or (kind == 'file' and not stat.S_ISREG(st.st_mode)):
        raise ManifestError(f'{what}: không phải {"thư mục" if kind == "dir" else "file thường"} (FIFO/thiết bị/thư mục/symlink bị từ chối)')
    if not POSIX:
        return
    if st.st_uid != os.getuid():
        raise ManifestError(f'{what}: thuộc UID {st.st_uid}, không phải UID hiện tại – từ chối')
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise ManifestError(f'{what}: mode {oct(stat.S_IMODE(st.st_mode))} mở cho group/other – từ chối (tool không tự chmod)')
    if kind == 'file' and st.st_nlink != 1:
        raise ManifestError(f'{what}: có {st.st_nlink} hardlink (alias) – từ chối')


def _open(name, flags, dir_fd, what):
    try:
        return os.open(name, flags, dir_fd=dir_fd) if dir_fd is not None else os.open(name, flags)
    except OSError as x:
        raise ManifestError(f'{what}: không mở được ({x.strerror}) – thiếu, symlink hoặc sai loại') from None


def lstat_private(path, what, kind):
    try:
        st = os.lstat(path)
    except OSError as x:
        raise ManifestError(f'{what}: không đọc được ({x})') from None
    if stat.S_ISLNK(st.st_mode): raise ManifestError(f'{what}: là symlink – từ chối')
    check_private(st, what, kind)
    return st


def _read_fd(fd, what, limit):
    st = os.fstat(fd)                     # loại/chủ/mode/nlink của CHÍNH FD đã mở, trước khi đọc byte nào
    check_private(st, what, 'file')
    if st.st_size > limit:
        raise ManifestError(f'{what}: {st.st_size} byte > giới hạn {limit}')
    out, n = [], 0
    while n <= limit:
        b = os.read(fd, min(1 << 20, limit + 1 - n))
        if not b: break
        out.append(b); n += len(b)
    if n > limit: raise ManifestError(f'{what}: > giới hạn {limit} byte')
    return b''.join(out)


def read_private(path, what, limit, dir_fd=None):
    """Mở O_NOFOLLOW|O_NONBLOCK (POSIX), kiểm fstat trên FD: file thường riêng của UID, nlink 1, size ≤ limit; đọc có giới hạn."""
    if not POSIX:
        lstat_private(path, what, 'file')
    fd = _open(path, OPEN_FILE, dir_fd, what)
    try:
        return _read_fd(fd, what, limit)
    finally:
        os.close(fd)


class Anchored:
    """Neo tại base (thư mục operator chọn: thư mục chứa manifest, hoặc thư mục run) rồi đi TỪNG thành phần bằng
    openat(O_NOFOLLOW|O_DIRECTORY): không thành phần nào dưới base được là symlink/alias, kể cả khi đổi giữa kiểm và đọc.
    Không kiểm/không chmod tổ tiên của base (thư mục chung). Windows: lstat từng thành phần (không có dirfd, có TOCTOU)."""
    def __init__(self, base, parts, what):
        self.fds, self.stats, self.what = [], [], what
        self.path = os.path.join(base, *parts)
        if not DIRFD:
            p = base
            self.base_stat = os.stat(base)
            for name in parts:
                p = os.path.join(p, name)
                st = os.lstat(p)
                if stat.S_ISLNK(st.st_mode): raise ManifestError(f'{what}: {p} là symlink – từ chối')
                self.stats.append(st)
            return
        fd = _open(base, OPEN_DIR, None, what)
        self.fds.append(fd); self.base_stat = os.fstat(fd)
        try:
            for name in parts:
                fd = _open(name, OPEN_DIR, fd, f'{what}: thành phần {name!r}')
                self.fds.append(fd); self.stats.append(os.fstat(fd))
        except BaseException:
            self.close(); raise

    def lstat(self, name):
        try:
            if DIRFD: return os.stat(name, dir_fd=self.fds[-1], follow_symlinks=False)
            return os.lstat(os.path.join(self.path, name))
        except OSError as x:
            raise ManifestError(f'{self.what}: {name} không đọc được ({x.strerror})') from None

    def read(self, name, what, limit):
        if DIRFD: return read_private(name, what, limit, dir_fd=self.fds[-1])
        return read_private(os.path.join(self.path, name), what, limit)

    def close(self):
        while self.fds: os.close(self.fds.pop())


def _rel_parts(local, what):
    if not isinstance(local, str) or os.path.isabs(local) or os.path.normpath(local) != local:
        raise ManifestError(f'{what}: local {local!r} phải là đường dẫn tương đối chuẩn dưới thư mục manifest')
    parts = local.split(os.sep)
    if any(p in ('', '.', '..') for p in parts):
        raise ManifestError(f'{what}: local {local!r} có thành phần ./.. – từ chối')
    return parts


def check_marker(raw, gid, entries):
    """GENERATION.json (bytes): đúng schema (v2 bind version; v1 cũ), gen_id, digest = canonical_digest(entries), 64 mục.
    Trả (sha256 marker, schema, privacy_at_creation)."""
    if len(raw) > MARKER_MAX: raise ManifestError(f'{GEN_MARKER} của generation {gid} quá lớn')
    marker = strict_json(raw, f'{GEN_MARKER} của generation {gid}')
    schema = marker.get('schema') if isinstance(marker, dict) else None
    if schema not in PROV_SCHEMA or set(marker) != (GEN_KEYS if schema == GEN_SCHEMA else GEN_KEYS_V1):
        raise ManifestError(f'{GEN_MARKER} của generation {gid} sai schema')
    v2 = schema == GEN_SCHEMA
    if any((VERSION_FIELD in e) != v2 for e in entries):
        raise ManifestError(f'{GEN_MARKER} generation {gid}: schema {schema} nhưng manifest {"thiếu" if v2 else "có"} version Drive (mixed)')
    if marker['generation'] != gid: raise ManifestError(f'{GEN_MARKER}: generation {marker["generation"]!r} ≠ manifest {gid!r}')
    if marker['manifest_digest'] != canonical_digest(entries):
        raise ManifestError(f'{GEN_MARKER} generation {gid}: digest ≠ manifest (sửa/trộn)')
    cols = ('id', 'slot', 'sha256', 'size', 'file') + ((VERSION_FIELD,) if v2 else ())
    want = sorted(tuple(dict(e, file=e['id'] + '.docx')[c] for c in cols) for e in entries)
    try:
        got = sorted(tuple(m[c] for c in cols) for m in marker['entries'])
        if any(set(m) != set(cols) for m in marker['entries']): got = None
    except (TypeError, KeyError):
        got = None
    if got != want: raise ManifestError(f'{GEN_MARKER} generation {gid}: danh sách 64 mục ≠ manifest')
    pac = marker.get('privacy_at_creation')
    if v2 and not (isinstance(pac, str) and pac): raise ManifestError(f'{GEN_MARKER} generation {gid}: thiếu privacy_at_creation')
    return hashlib.sha256(raw).hexdigest(), schema, pac


def verify_generation(entries, base_dir):
    """Hợp đồng generation (dl.py), kiểm KHI ĐỌC, neo tại thư mục chứa manifest (Anchored): local tương đối chuẩn
    <root>/generations/<gen_id>/<id>.docx, không thành phần nào là symlink (g4 alias, generations, gen dir, file);
    POSIX: generations/, gen dir, marker, DOCX thuộc UID, không quyền group/other, không hardlink; marker đọc qua FD.
    Đây chỉ là NHẤT QUÁN CỤC BỘ, không phải xác thực nguồn gốc (xem xl.py --expect-*).
    Trả (provenance, marker_bytes); legacy -> (LEGACY_PROV, None) và không bao giờ được coi là đã xác minh."""
    marked = [e for e in entries if 'generation' in e]
    if not marked:
        for e in entries:
            d = os.path.dirname(os.path.abspath(_loc(e, base_dir)))
            if os.path.basename(os.path.dirname(d)) == 'generations' or os.path.lexists(os.path.join(d, GEN_MARKER)):
                raise ManifestError(f'{e["slot"]}: manifest legacy (không generation) trỏ vào thư mục generation – từ chối hạ cấp')
        return dict(LEGACY_PROV), None
    if len(marked) != len(entries):
        raise ManifestError('manifest trộn mục có/không generation (mixed) – từ chối')
    gids = {e['generation'] for e in entries if isinstance(e['generation'], str)}
    if len(gids) != 1 or any(not isinstance(e['generation'], str) for e in entries):
        raise ManifestError(f'manifest trộn nhiều generation {sorted(gids)} (mixed) – từ chối')
    gid = gids.pop()
    if not GEN_ID.fullmatch(gid): raise ManifestError(f'generation id sai dạng: {gid!r}')
    prefixes = set()
    for e in entries:
        parts = _rel_parts(e['local'], e['slot'])
        if len(parts) < 3 or parts[-1] != e['id'] + '.docx' or parts[-2] != gid or parts[-3] != 'generations':
            raise ManifestError(f'{e["slot"]}: local {e["local"]} không nằm đúng generations/{gid}/{e["id"]}.docx (rebind/thoát đường dẫn)')
        prefixes.add(tuple(parts[:-1]))
    if len(prefixes) != 1: raise ManifestError(f'generation {gid}: file nằm ở nhiều thư mục {sorted(prefixes)}')
    prefix = list(prefixes.pop())
    a = Anchored(base_dir, prefix, f'generation {gid}')
    try:
        check_private(a.stats[-2], 'thư mục generations/', 'dir')
        check_private(a.stats[-1], f'generation {gid}', 'dir')
        for e in entries:
            st = a.lstat(e['id'] + '.docx')
            if stat.S_ISLNK(st.st_mode): raise ManifestError(f'{e["slot"]} local: là symlink – từ chối')
            check_private(st, f'{e["slot"]} local', 'file')
            e['local_anchor'] = (base_dir, prefix, e['id'] + '.docx')
        raw = a.read(GEN_MARKER, f'{GEN_MARKER} của generation {gid}', MARKER_MAX)
    finally:
        a.close()
    sha, schema, pac = check_marker(raw, gid, entries)
    return {'schema': PROV_SCHEMA[schema], 'generation': gid, 'marker_sha256': sha, 'privacy': PRIVACY,
            'privacy_at_creation': pac}, raw


def load_manifest(path, check_files=True, with_provenance=False):
    """Manifest/con trỏ đọc như file riêng (FD O_NOFOLLOW|O_NONBLOCK, chủ = UID, 0600, nlink 1, ≤16 MiB, JSON không khoá trùng).
    with_provenance=True -> (entries, provenance, marker_bytes|None)."""
    entries = strict_json(read_private(str(path), f'manifest {os.path.basename(str(path))}', MANIFEST_MAX), 'manifest')
    base = os.path.dirname(os.path.abspath(path))
    good = validate(entries, base, check_files)
    prov, raw = verify_generation(good, base)
    return (good, prov, raw) if with_provenance else good


def snapshot(entry, lim=None, private=False):
    """Đọc bytes MỘT lần (có giới hạn), xác minh size + sha256; phân tích phải dùng đúng bytes này.
    private=True: FD O_NOFOLLOW|O_NONBLOCK + kiểm file thường riêng; entry generation đi qua đường neo (Anchored)."""
    lim = lim or kd_zip.limits()
    loc = entry.get('local_abs') or entry['local']
    if private and entry.get('local_anchor'):
        base, prefix, name = entry['local_anchor']
        a = Anchored(base, prefix, f'{entry["slot"]} local')
        try: data = a.read(name, f'{entry["slot"]} local', lim['docx'])
        finally: a.close()
    elif private:
        data = read_private(loc, f'{entry["slot"]} local', lim['docx'])
    else:
        with open(loc, 'rb') as fh:
            data = fh.read(lim['docx'] + 1)
    if len(data) > lim['docx']:
        raise ManifestError(f'{entry["slot"]}: file > giới hạn docx {lim["docx"]}')
    got = hashlib.sha256(data).hexdigest()
    if len(data) != entry['size'] or got != entry['sha256']:
        raise ManifestError(f'{entry["slot"]}: sha256/size của bytes thực ({got[:12]}…, {len(data)}) ≠ manifest')
    return data


def fsync_dir(d):
    if os.name != 'posix': return
    fd = os.open(d, os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)


def private_dir(path, new=False):
    """Thư mục riêng chủ sở hữu: tạo 0700 ngay khi mkdir (không phụ thuộc umask). Thư mục đã có thì KHÔNG chmod
    (có thể là thư mục chung): chỉ nhận nếu là thư mục thật của chính UID này và không mở cho group/other.
    Windows: không có bit POSIX – chỉ tạo thư mục, quyền theo ACL hồ sơ người dùng (giới hạn ghi trong báo cáo)."""
    try:
        os.mkdir(path, 0o700)
        if os.name == 'posix': os.chmod(path, 0o700)      # umask lạ (vd 0o700) không làm hỏng; chạy trước mọi lần ghi
        return path
    except FileExistsError:
        if new: raise
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ManifestError(f'{path}: không phải thư mục thật (symlink?) – từ chối')
    if os.name == 'posix' and (st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077):
        raise ManifestError(f'{path}: thư mục riêng phải thuộc UID hiện tại và mode 0700 (đang {oct(stat.S_IMODE(st.st_mode))}); '
                            f'chủ sở hữu tự kiểm rồi chmod 700 – tool không tự chmod thư mục có sẵn')
    return path


def atomic_write_bytes(path, data):
    """mkstemp (0600, owner-only) cùng thư mục -> fsync file -> os.replace -> fsync thư mục."""
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', suffix='.tmp', dir=d)
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(data); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try: os.unlink(tmp)
        except OSError: pass
        raise
    fsync_dir(d)


def atomic_write_json(path, obj):
    atomic_write_bytes(path, json.dumps(obj, ensure_ascii=False, indent=1).encode('utf-8'))
