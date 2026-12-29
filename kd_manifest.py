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
import tempfile

import kd_zip

EXPECTED_SLOTS = frozenset({f'U{u} L{l}' for u in range(1, 21) for l in (1, 2, 3)} | {f'R{i}' for i in range(1, 5)})
FIELDS = ('id', 'name', 'path', 'slot', 'local', 'modifiedTime', 'sha256', 'size')
DIGEST_FIELDS = ('id', 'name', 'path', 'slot', 'modifiedTime', 'sha256', 'size')
SCHEMA = 'kiemdem-result/1'
CODE_FILES = ('kd.py', 'kd_zip.py', 'kd_manifest.py', 'run.py', 'xl.py')
HERE = os.path.dirname(os.path.abspath(__file__))


class ManifestError(ValueError):
    def __init__(self, problems):
        self.problems = list(problems) if isinstance(problems, (list, tuple)) else [problems]
        super().__init__('; '.join(self.problems))


def slot_from_name(name):
    m = re.search(r'review\s*(\d)', name, re.I)
    if m: return f'R{m.group(1)}'
    u, l = re.search(r'U\s*(\d+)', name), re.search(r'L\s*(\d)', name)
    if not (u and l): raise ManifestError(f'không đọc được slot (Unit/Lesson) từ tên file: {name}')
    return f'U{int(u.group(1))} L{l.group(1)}'


def hk_from_path(path):
    hks = [h for h in ('1', '2') if f'/HK {h}/' in path]
    if len(hks) != 1: raise ManifestError(f'không xác định được HK từ đường dẫn: {path}')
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
        try: hk_from_path(e['path'])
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


def load_manifest(path, check_files=True):
    with open(path, encoding='utf-8') as fh:
        entries = json.load(fh)
    return validate(entries, os.path.dirname(os.path.abspath(path)), check_files)


def snapshot(entry, lim=None):
    """Đọc bytes MỘT lần (có giới hạn), xác minh size + sha256; phân tích phải dùng đúng bytes này."""
    lim = lim or kd_zip.limits()
    loc = entry.get('local_abs') or entry['local']
    with open(loc, 'rb') as fh:
        data = fh.read(lim['docx'] + 1)
    if len(data) > lim['docx']:
        raise ManifestError(f'{entry["slot"]}: file > giới hạn docx {lim["docx"]}')
    got = hashlib.sha256(data).hexdigest()
    if len(data) != entry['size'] or got != entry['sha256']:
        raise ManifestError(f'{entry["slot"]}: sha256/size của bytes thực ({got[:12]}…, {len(data)}) ≠ manifest')
    return data


def atomic_write_bytes(path, data):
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


def atomic_write_json(path, obj):
    atomic_write_bytes(path, json.dumps(obj, ensure_ascii=False, indent=1).encode('utf-8'))
