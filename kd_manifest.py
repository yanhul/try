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
GEN_SCHEMA = 'kiemdem-generation/1'
GEN_MARKER = 'GENERATION.json'
GEN_KEYS = frozenset({'schema', 'generation', 'manifest_digest', 'entries'})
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


def canonical_digest(entries):
    rows = sorted(({k: e.get(k) for k in DIGEST_FIELDS} for e in entries), key=lambda e: str(e['slot']))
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
        if miss or bad:
            p.append(f'mục {i} ({e.get("name")}): thiếu {miss} / sai kiểu {sorted(set(bad))} (schema; cần sha256, size...)'); continue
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
PROV_KEYS = frozenset({'schema', 'generation', 'marker_sha256', 'privacy'})
LEGACY_PROV = {'schema': 'legacy', 'generation': None, 'marker_sha256': None, 'privacy': None}


def _loc(e, base_dir):
    return e.get('local_abs') or (e['local'] if os.path.isabs(e['local']) else os.path.join(base_dir, e['local']))


def check_private(st, what, kind):
    """kind 'dir'|'file'. POSIX: chủ = UID hiện tại, không bit group/other, file không có hardlink thứ hai.
    Chỉ KIỂM – không chmod/xoá dữ liệu có sẵn. Windows: không kiểm được (PRIVACY = UNKNOWN)."""
    if (kind == 'dir' and not stat.S_ISDIR(st.st_mode)) or (kind == 'file' and not stat.S_ISREG(st.st_mode)):
        raise ManifestError(f'{what}: không phải {"thư mục" if kind == "dir" else "file thường"}')
    if not POSIX:
        return
    if st.st_uid != os.getuid():
        raise ManifestError(f'{what}: thuộc UID {st.st_uid}, không phải UID hiện tại – từ chối')
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise ManifestError(f'{what}: mode {oct(stat.S_IMODE(st.st_mode))} mở cho group/other – từ chối (tool không tự chmod)')
    if kind == 'file' and st.st_nlink != 1:
        raise ManifestError(f'{what}: có {st.st_nlink} hardlink (alias) – từ chối')


def lstat_private(path, what, kind):
    try:
        st = os.lstat(path)
    except OSError as x:
        raise ManifestError(f'{what}: không đọc được ({x})') from None
    if stat.S_ISLNK(st.st_mode): raise ManifestError(f'{what}: là symlink – từ chối')
    check_private(st, what, kind)
    return st


def read_private(path, what, limit):
    """Mở file KHÔNG theo symlink (O_NOFOLLOW), fstat trên chính FD đã mở: file thường riêng của UID; đọc ≤ limit+1."""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(path, flags)
    except OSError as x:
        raise ManifestError(f'{what}: không mở được ({x}) – thiếu hoặc symlink?') from None
    try:
        check_private(os.fstat(fd), what, 'file')
        fh = os.fdopen(fd, 'rb'); fd = None
        with fh:
            return fh.read(limit + 1)
    finally:
        if fd is not None: os.close(fd)


def check_marker(raw, gid, entries):
    """Nội dung GENERATION.json (bytes) phải đúng schema, đúng gen_id, digest = canonical_digest(entries), đủ 64 mục."""
    try:
        marker = json.loads(raw.decode('utf-8')) if len(raw) <= MARKER_MAX else None
    except ValueError:
        marker = None
    if not isinstance(marker, dict) or set(marker) != GEN_KEYS or marker.get('schema') != GEN_SCHEMA:
        raise ManifestError(f'{GEN_MARKER} của generation {gid} sai schema')
    if marker['generation'] != gid: raise ManifestError(f'{GEN_MARKER}: generation {marker["generation"]!r} ≠ manifest {gid!r}')
    if marker['manifest_digest'] != canonical_digest(entries):
        raise ManifestError(f'{GEN_MARKER} generation {gid}: digest ≠ manifest (sửa/trộn)')
    want = sorted((e['id'], e['slot'], e['sha256'], e['size'], e['id'] + '.docx') for e in entries)
    try:
        got = sorted((m['id'], m['slot'], m['sha256'], m['size'], m['file']) for m in marker['entries'])
    except (TypeError, KeyError):
        got = None
    if got != want: raise ManifestError(f'{GEN_MARKER} generation {gid}: danh sách 64 mục ≠ manifest')
    return hashlib.sha256(raw).hexdigest()


def verify_generation(entries, base_dir):
    """Hợp đồng generation (dl.py), kiểm KHI ĐỌC: 1 gen_id; mọi file = generations/<gen_id>/<id>.docx thật (không symlink,
    canonical path, không thoát đường dẫn); POSIX: generations/, thư mục generation, marker, DOCX thuộc UID hiện tại,
    không quyền group/other, không hardlink; marker đọc qua FD O_NOFOLLOW và khớp digest + 64 mục.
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
    gdirs = set()
    for e in entries:
        loc = os.path.abspath(_loc(e, base_dir))
        d = os.path.dirname(loc)
        if os.path.basename(loc) != e['id'] + '.docx' or os.path.basename(d) != gid or os.path.basename(os.path.dirname(d)) != 'generations':
            raise ManifestError(f'{e["slot"]}: local {e["local"]} không nằm đúng generations/{gid}/{e["id"]}.docx (rebind/thoát đường dẫn)')
        gdirs.add(d)
    if len(gdirs) != 1: raise ManifestError(f'generation {gid}: file nằm ở nhiều thư mục {sorted(gdirs)}')
    gdir = gdirs.pop()
    gens = os.path.dirname(gdir)
    lstat_private(gens, 'thư mục generations/', 'dir')
    lstat_private(gdir, f'generation {gid}', 'dir')
    real = os.path.realpath(gdir)
    if real != os.path.join(os.path.realpath(os.path.dirname(gens)), 'generations', gid):
        raise ManifestError(f'generation {gid}: đường dẫn canonical khác (symlink/rebind tổ tiên) – từ chối')
    for e in entries:
        loc = os.path.join(gdir, e['id'] + '.docx')
        lstat_private(loc, f'{e["slot"]} local', 'file')
        if os.path.realpath(loc) != os.path.join(real, e['id'] + '.docx'):
            raise ManifestError(f'{e["slot"]}: local không phải file thường trong generation {gid}')
    raw = read_private(os.path.join(gdir, GEN_MARKER), f'{GEN_MARKER} của generation {gid}', MARKER_MAX)
    sha = check_marker(raw, gid, entries)
    return {'schema': 'generation', 'generation': gid, 'marker_sha256': sha, 'privacy': PRIVACY}, raw


def load_manifest(path, check_files=True, with_provenance=False):
    """with_provenance=True -> (entries, provenance, marker_bytes|None)."""
    with open(path, encoding='utf-8') as fh:
        entries = json.load(fh)
    base = os.path.dirname(os.path.abspath(path))
    good = validate(entries, base, check_files)
    prov, raw = verify_generation(good, base)
    return (good, prov, raw) if with_provenance else good


def snapshot(entry, lim=None, private=False):
    """Đọc bytes MỘT lần (có giới hạn), xác minh size + sha256; phân tích phải dùng đúng bytes này.
    private=True: mở qua FD O_NOFOLLOW và kiểm file thường riêng của UID (generation, inputs của run)."""
    lim = lim or kd_zip.limits()
    loc = entry.get('local_abs') or entry['local']
    if private:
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
