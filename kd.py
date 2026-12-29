"""Kiem dem khoi luong chinh sua GlobalSpeak 4 theo Quy dinh v05.
Usage: python3 -I kd.py <docx>... -> in JSON ket qua tung cau (stdout)"""
import sys, re, json, zipfile, unicodedata
from datetime import datetime, timezone
from lxml import etree

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
def q(t): return '{%s}%s' % (W, t)
EXPERT = {'9900ff', 'ff00ff'}
BTV = {'0000ff'}
EDIT = EXPERT | BTV
DEADLINE = '2026-09-15T23:59:59Z'  # UTC; mui gio cua han (UTC hay gio VN) la quyet dinh cua chu so huu

# DOCX lay tu Drive la du lieu khong tin cay: khong nap DTD/entity, khong mang (chong XXE / billion laughs)
PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)

def parse_xml(data, name):
    root = etree.fromstring(data, PARSER)
    if root.getroottree().docinfo.doctype:
        raise ValueError(f'{name}: XML co DOCTYPE/DTD – Word khong tao ra, tu choi doc')
    return root

def _ts(s):
    """chuoi ngay Track Changes -> datetime UTC; None neu rong/khong hop le/khong co mui gio"""
    if not s: return None
    try: d = datetime.fromisoformat(s.strip().replace('z', 'Z').replace('Z', '+00:00'))
    except ValueError: return None
    if d.tzinfo is None: return None   # khong ro mui gio -> khong so sanh duoc voi han
    return d.astimezone(timezone.utc)

DEADLINE_TS = _ts(DEADLINE)

def when(s):
    """None -> 'none' (khong co track change); '' / khong hop le -> 'nodate'; 'in' | 'late' so voi han"""
    if s is None: return 'none'
    d = _ts(s)
    if d is None: return 'nodate'
    return 'late' if d > DEADLINE_TS else 'in'

def norm(s):
    s = unicodedata.normalize('NFC', s).lower().replace('’', "'").replace('‘', "'")
    return re.sub(r'\s+', ' ', s).strip()

# ---------- run extraction ----------
def run_info(r):
    """-> dict(t, color, strike, hl, img, ins_date, del_date) hoac None"""
    t = ''.join(x.text or '' for x in r.iter(q('t'), q('delText')))
    nimg = len(r.findall('.//' + q('drawing'))) + len(r.findall('.//' + q('pict')))
    img = nimg > 0
    if not t and not img:
        return None
    rp = r.find(q('rPr'))
    color = strike = hl = None
    if rp is not None:
        c = rp.find(q('color'))
        if c is not None: color = (c.get(q('val')) or '').lower()
        s = rp.find(q('strike'))
        if s is None: s = rp.find(q('dstrike'))
        if s is not None and s.get(q('val'), 'true') not in ('0', 'false'): strike = True
        h = rp.find(q('highlight'))
        if h is not None: hl = h.get(q('val'))
        sh = rp.find(q('shd'))
        if hl is None and sh is not None and (sh.get(q('fill')) or 'auto').lower() not in ('auto', 'ffffff'):
            hl = sh.get(q('fill'))
    ins = dl = None
    p = r.getparent()
    while p is not None and p.tag != q('tc'):
        if p.tag in (q('ins'), q('moveTo')) and ins is None: ins = p.get(q('date'), '')
        if p.tag in (q('del'), q('moveFrom')) and dl is None: dl = p.get(q('date'), '')
        if p.tag == q('hyperlink') and color in BTV: color = None  # xanh hyperlink khong tinh
        p = p.getparent()
    if color == '0563c1': color = None
    return dict(t=t, color=color, strike=bool(strike), hl=hl, img=img, nimg=nimg, ins=ins, dl=dl)

def classify_run(ri):
    """Trang thai cua run TAI THOI HAN -> ('new'|'old'|'gone'|None, flag).
    None = chua ton tai tai thoi han (chen sau han)."""
    wi, wd = when(ri['ins']), when(ri['dl'])
    if wi == 'late':
        return None, 'ins_late'           # them sau thoi han: coi nhu khong co
    flag = 'nodate' if 'nodate' in (wi, wd) else None
    if wd in ('in', 'nodate'):
        return 'gone', flag               # da xoa truoc han (khong ngay: coi nhu trong han + can xac minh)
    if wd == 'late' and not flag: flag = 'del_late'   # xoa sau han: tai thoi han van con
    if ri['strike']: return 'gone', flag
    if ri['color'] in EDIT: return 'new', flag
    if wi in ('in', 'nodate'): return 'new', flag or 'ins'   # track change trong han, khong to mau
    return 'old', flag

# ---------- table / heading parsing ----------
COMP_RULES = [
    (r'\btest\b', 'Test'), (r"let'?s watch", "Let's watch"), (r'quiz show', 'Game'), (r'\bquiz\b', 'Quiz'),
    (r"let'?s (read|listen)", "Let's read/listen"), (r"let'?s talk", "Let's talk"),
    (r'self[- ]?check', 'Self-check'), (r'\bgame\b', 'Game'),
    (r'^\W*[ivx\d]*\W*vocabulary', 'Vocabulary'), (r'^\W*[ivx\d]*\W*(sentence )?structure', 'Sentence structures'),
    (r'^\W*[ivx\d]*\W*listening', 'Listening'), (r'^\W*[ivx\d]*\W*reading', 'Reading'), (r'^\W*[ivx\d]*\W*writing', 'Writing'),
]
HEAD_KEYS = [('stt', r'^(\d+\s*)?(câu|stt)$|^(\d+\s*)?(câu|stt)\b(?! hỏi)'), ('act', r'hoạt động|lệnh|activity|instruction'),
             ('audio', r'audio|âm thanh'), ('passage', r'bài đọc|đoạn văn|passage'),
             ('disp', r'hiển thị|câu hỏi|question|display'), ('dist', r'nhiễu|distractor'),
             ('img', r'^(tranh|hình|ảnh)'), ('word', r'^(từ|chữ|đáp án|câu|lời)')]

def para_text(p):
    return ''.join(x.text or '' for x in p.iter(q('t')))

def para_live(p):
    """paragraph co ton tai trong pham vi (khong phai ins sau han)"""
    for r in p.iter(q('r')):
        ri = run_info(r)
        if ri and classify_run(ri)[0] is not None: return True
    return False

def row_cells(tr):
    """-> list of (gridcol, tc, vmerge_continue)"""
    out, col = [], 0
    trpr = tr.find(q('trPr'))
    if trpr is not None:
        gb = trpr.find(q('gridBefore'))
        if gb is not None: col += int(gb.get(q('val')) or 0)
    for tc in tr.findall(q('tc')):
        pr = tc.find(q('tcPr')); span = 1; vcont = False
        if pr is not None:
            gs = pr.find(q('gridSpan'))
            if gs is not None: span = int(gs.get(q('val')) or 1)
            vm = pr.find(q('vMerge'))
            if vm is not None and vm.get(q('val')) in (None, 'continue'): vcont = True
        out.append((col, tc, vcont)); col += span
    return out

def cell_runs(tc):
    res = []
    for p in tc.iter(q('p')):
        for r in p.iter(q('r')):
            if r.getparent().tag == q('r'): continue
            ri = run_info(r)
            if ri: res.append(ri)
        res.append(dict(t='\n', color=None, strike=False, hl=None, img=False, ins=None, dl=None, br=True))
    return res

# ---------- question analysis ----------
VERBS = [('match', r'\bmatch'), ('reorder', r'\b(re-?order|arrange|put .* in order|order)\b'),
         ('tf', r'true|false|\bt/f\b'), ('complete', r'\b(complete|fill)'), ('choose', r'\b(choose|tap|circle|select|odd one|click)'),
         ('answer', r'\banswer'), ('write', r'\bwrite\b'), ('speak', r'\b(repeat|say|talk|speak|record)')]
MODES = [('listen', r'\blisten'), ('read', r'\bread\b'), ('watch', r'\bwatch'), ('look', r'\blook')]

def tags(s, table):
    s = norm(s); return {k for k, rx in table if re.search(rx, s)}

def is_media(ri, col):
    if col == 'audio': return 'audio'
    if col == 'img': return 'img'
    if ri['img'] or (ri['hl'] or '').lower() in ('green', 'brightgreen', '00ff00'): return 'img'
    return None

def analyze_question(rows, comp, colmap):
    """rows: list of list(gridcol,tc,vcont). -> dict"""
    segs = []  # (col, ri, state)
    flags_pre = []
    for cells in rows:
        for gcol, tc, vcont in cells:
            if vcont: continue
            col = colmap.get(gcol, 'disp')
            for ri in cell_runs(tc):
                if ri.get('br'): continue
                st, flag = classify_run(ri)
                if flag == 'nodate' and 'Track Changes không có ngày – cần xác minh' not in flags_pre: flags_pre.append('Track Changes không có ngày – cần xác minh')
                if st: segs.append((col, ri, st))
    def chars(pred):
        return sum(len(re.sub(r'\s', '', ri['t'])) for c, ri, st in segs if pred(c, ri, st))
    stt_old = ''.join(ri['t'] for c, ri, st in segs if c == 'stt' and st != 'new').strip()
    stt_new = ''.join(ri['t'] for c, ri, st in segs if c == 'stt' and st != 'gone').strip()
    stt_live = re.sub(r'\D', ' ', re.sub(r'\(.*?\)', '', stt_new)).split()
    stt_struck = re.sub(r'\(.*?\)', '', ''.join(ri['t'] for c, ri, st in segs if c == 'stt' and st == 'gone')).strip()
    body = lambda c: c != 'stt'
    live = chars(lambda c, ri, st: body(c) and st != 'gone')
    gone = chars(lambda c, ri, st: body(c) and st == 'gone')
    notes, flags = [], list(flags_pre)
    res = dict(comp=comp, stt=stt_new or stt_old, group=None, notes=notes, flags=flags,
               act=' '.join(ri['t'] for c, ri, st in segs if c == 'act' and st != 'gone').strip()[:60], nrows=len(rows),
               body=re.sub(r'\W+', '', norm(''.join(ri['t'] for c, ri, st in segs if c not in ('stt',) and st != 'gone'))))
    if not segs:
        return None
    # cau bo: khong con noi dung (hoac STT bi gach va toan bo noi dung gach)
    img_live = sum(1 for c, ri, st in segs if body(c) and ri['img'] and st != 'gone')
    if live == 0 and img_live == 0 and (gone or stt_struck):
        res.update(group='BỎ', stt=stt_old); return res
    if stt_struck and not stt_live:
        flags.append('STT bị gạch nhưng nội dung còn – cần xác minh câu bỏ hay giữ')
    newsegs = [(c, ri) for c, ri, st in segs if st == 'new' and body(c) and ri['t'].strip() or (st == 'new' and ri['img'])]
    gonesegs = [(c, ri) for c, ri, st in segs if st == 'gone' and body(c)]
    ch_text = any(is_media(ri, c) is None for c, ri in newsegs + gonesegs)
    ch_media = any(is_media(ri, c) for c, ri in newsegs + gonesegs)
    stt_changed = bool(stt_struck and stt_live) or (any(c == 'stt' and st == 'new' for c, ri, st in segs) and stt_old)
    colors = {ri['color'] for c, ri, st in segs if st == 'new' and ri['color']}
    if colors & BTV: notes.append('BTV tự sửa')
    if any(ri['ins'] and st == 'new' and ri['color'] not in EDIT for c, ri, st in segs): notes.append('Track Changes')
    if not (newsegs or gonesegs or stt_changed):
        res.update(group='KHÔNG SỬA'); return res
    # --- MOI ---
    A = chars(lambda c, ri, st: body(c) and st == 'new' and ri['color'] in EDIT)
    B = live
    audio_kept = chars(lambda c, ri, st: c == 'audio' and st != 'old') == 0 and chars(lambda c, ri, st: c == 'audio' and st == 'old') > 0
    if audio_kept:
        B -= chars(lambda c, ri, st: c == 'audio' and st == 'old')
    ratio = A / B if B else 0
    if not B: flags.append('Không xác định được nội dung để tính tỷ lệ (B=0)')
    res['ty_le_viet_moi'] = round(ratio * 100, 1) if B else None
    if gone: res['ty_le_bi_xoa'] = round(gone / (gone + chars(lambda c, ri, st: body(c) and st == 'old')) * 100, 1)
    if stt_struck and stt_live: notes.append(f'STT {stt_struck} → {" ".join(stt_live)}')
    if ratio >= 0.8:
        res['group'] = 'MỚI'
        notes.append(f'Tỷ lệ viết mới {res["ty_le_viet_moi"]}%' + (' (giữ audio cũ, không tính audio)' if audio_kept else ''))
        if ratio >= 0.999 and not gone: notes.append('Chưa đối chiếu file gốc')
        return res
    # --- THAY DANG ---
    act_old = ' '.join(ri['t'] for c, ri, st in segs if c == 'act' and st != 'new')
    act_new = ' '.join(ri['t'] for c, ri, st in segs if c == 'act' and st != 'gone')
    act_changed = any(c == 'act' for c, ri in newsegs + gonesegs)
    vo, vn = tags(act_old, VERBS), tags(act_new, VERBS)
    mo, mn = tags(act_old, MODES), tags(act_new, MODES)
    au_old = chars(lambda c, ri, st: c == 'audio' and st != 'new')
    au_new = chars(lambda c, ri, st: c == 'audio' and st != 'gone')
    img_old = sum(ri['nimg'] for c, ri, st in segs if ri['img'] and st != 'new')
    img_new = sum(ri['nimg'] for c, ri, st in segs if ri['img'] and st != 'gone')
    td = []
    if act_changed and vo and vn and not (vo & vn):
        td.append(f'Thao tác: {act_old.strip()} → {act_new.strip()}')
    if au_old and not au_new: td.append('Bỏ audio')
    if not au_old and au_new: td.append('Bổ sung audio')
    if img_old and not img_new: td.append('Bỏ toàn bộ hình')
    if not img_old and img_new: td.append('Bổ sung hình')
    if act_changed and act_old.strip() and ('listen' in mo) != ('listen' in mn) and not td:
        flags.append(f'Đổi Listen/Read ({act_old.strip()} → {act_new.strip()}) chưa rõ thêm/bỏ audio – cần xác minh')
    if act_changed and vo and vn and vo != vn and not td:
        flags.append(f'Lệnh đổi một phần ({act_old.strip()} → {act_new.strip()}) – tạm SỬA Text, kiểm tra thay dạng')
    if td:
        res['group'] = 'THAY DẠNG'; notes.extend(td)
        if any(t.startswith('Thao tác') for t in td): flags.append('Kiểm tra TH13: lệnh cũ ghi sai, dạng thực tế không đổi?')
        return res
    # nghi bo sung stem
    if any(c in ('disp', 'act') and re.search(r'\?\s*$', ri['t'].strip()) for c, ri in newsegs):
        flags.append('Bổ sung câu hỏi dẫn – nếu bản gốc chưa có stem chữ thì THAY DẠNG (mục VI)')
    if ch_media and any(c == 'audio' for c, ri in newsegs + gonesegs) and 'read' in mn and 'listen' not in mn:
        flags.append('Sửa ở cột Audio nhưng dạng Read – có thể là Text (mục VII)')
    if ch_text or (stt_changed and not ch_media): grp = 'SỬA Text'
    else: grp = None
    if ch_media: grp = 'SỬA Text + Hình ảnh/Audio' if grp else 'SỬA Hình ảnh/Audio'
    if stt_changed and not (newsegs or gonesegs): notes.append('Chỉ thay đổi trật tự câu STT')
    res['group'] = grp
    return res

def has_header(tbl):
    for tr in tbl.findall(q('tr'))[:4]:
        ks = set()
        for tc in tr.findall(q('tc')):
            ht = norm(''.join(x.text or '' for p in tc.findall(q('p')) for x in p.iter(q('t'))))
            for k, rx in HEAD_KEYS:
                if re.search(rx, ht): ks.add(k); break
        if 'stt' in ks and ks & {'disp', 'act', 'img', 'word'}: return True
        if ('disp' in ks or 'audio' in ks) and tr.findall(q('tc')) and not ''.join(x.text or '' for x in tr.findall(q('tc'))[0].iter(q('t'))).strip(): return True
    return False

def unwrap(root):
    """Go bo w:sdt / w:customXml / w:smartTag, giu noi dung ben trong (tranh bo sot hang/bang)."""
    changed = True
    while changed:
        changed = False
        for tag in ('sdt', 'customXml', 'smartTag'):
            for el in list(root.iter(q(tag))):
                par = el.getparent()
                if par is None: continue
                inner = el.find(q('sdtContent')) if tag == 'sdt' else el
                kids = [k for k in (inner if inner is not None else []) if k.tag not in (q('sdtPr'), q('sdtEndPr'), q('customXmlPr'), q('smartTagPr'))]
                i = par.index(el)
                for k in reversed(kids): par.insert(i, k)
                par.remove(el); changed = True
    return root

def analyze(path):
    with zipfile.ZipFile(path) as z:
        doc = z.read('word/document.xml')
        com = z.read('word/comments.xml') if 'word/comments.xml' in z.namelist() else None
    root = unwrap(parse_xml(doc, 'word/document.xml'))
    body = root.find(q('body'))
    out, tables = [], []
    st = dict(comp=None, sub='')
    def walk(elems):
        comp, sub = st['comp'], st['sub']
        for el in elems:
            if el.tag == q('p'):
                t = norm(para_text(el))
                if not t or not para_live(el): continue
                for rx, name in COMP_RULES:
                    if re.search(rx, t) and len(t) < 120:
                        comp, sub = name, ''; break
                hd = re.match(r'^\W*(\d+(\.\d+)*\.?\s*)?(bộ\b|cb\b|nc\b|nâng cao|cơ bản)', t)  # chi tieu de, bo dong "Lay cau CB..."
                if hd and re.search(r'nâng cao|\bnc\b', t[:40]): sub = 'NC'
                elif hd and re.search(r'cơ bản|\bcb\b', t[:40]): sub = 'CB'
            elif el.tag == q('tbl'):
                if el.find('.//' + q('tc') + '//' + q('tbl')) is not None and not has_header(el):
                    st['comp'], st['sub'] = comp, sub
                    for tr in el.findall(q('tr')):
                        for tc in tr.findall(q('tc')): walk(list(tc))
                    comp, sub = st['comp'], st['sub']
                    continue
                trs = [tr for tr in el.iter(q('tr')) if tr.getparent() is el or tr.getparent().getparent() is el]
                colmap, expect, qrows, qs = None, None, [], []
                first = row_cells(trs[0]) if trs else []
                ft = norm(''.join(x.text or '' for x in first[0][1].iter(q('t')))) if first else ''
                if tables and tables[-1].get('colmap') and re.fullmatch(r'\d+(\s+\d+)?(\s*\(.*\))?', ft) and tables[-1]['comp'].startswith(comp or '?'):
                    colmap = tables[-1]['colmap']; cont = tables[-1]
                else: cont = None
                for tr in trs:
                    cells = row_cells(tr)
                    if colmap is None:
                        m = {}
                        for gcol, tc, _ in cells:
                            ht = norm(''.join(x.text or '' for x in tc.iter(q('t'))))
                            for k, rx in HEAD_KEYS:
                                if re.search(rx, ht) and k not in m.values(): m[gcol] = k; break
                            mm = re.match(r'(\d+)\s*câu', ht)
                            if mm: expect = int(mm.group(1))
                        if 'stt' not in m.values() and ('disp' in m.values() or 'audio' in m.values()) and len(cells) >= 2:
                            empt = [g for g, tc, _ in cells if g not in m and not ''.join(x.text or '' for x in tc.iter(q('t'))).strip()]
                            if empt and empt[0] == cells[0][0]:
                                m[empt[0]] = 'stt'
                                if len(empt) > 1 and empt[1] == cells[1][0]: m[empt[1]] = 'act'
                        if 'stt' in m.values() and set(m.values()) & {'disp', 'act', 'img', 'word'}:
                            colmap = m
                        continue
                    # live check: row inserted after deadline?
                    if not any(classify_run(ri)[0] for _, tc, v in cells for ri in cell_runs(tc) if not ri.get('br')):
                        continue
                    stt_cell = [tc for g, tc, v in cells if colmap.get(g) == 'stt' and not v]
                    stt_txt = ''.join(x.text or '' for tc in stt_cell for x in tc.iter(q('t'), q('delText'))).strip()
                    if stt_txt and re.search(r'\d', stt_txt) and len(stt_txt) < 12 or not qrows:
                        if qrows: qs.append(qrows)
                        qrows = [cells]
                    else:
                        qrows.append(cells)
                if qrows: qs.append(qrows)
                if colmap is None: continue
                c = (comp or '?') + (f' {sub}' if sub and comp in ('Quiz', "Let's read/listen") else '')
                n = 0
                for rows in qs:
                    r = analyze_question(rows, c, colmap)
                    if r:
                        out.append(r); n += r['group'] != 'BỎ'
                if cont:
                    cont['counted'] += n
                    if qs: cont.setdefault('joined', []).append(''.join(x.text or '' for g, tc, v in qs[0][0] for x in tc.iter(q('t')))[:3])
                else: tables.append(dict(comp=c, expect=expect, counted=n, colmap=colmap))
        st['comp'], st['sub'] = comp, sub
    walk(list(body))
    # Quy dinh I.8: cau CB dung lai trong bo NC khong tinh 2 lan
    import difflib
    for x in out:
        if x['comp'].endswith(' NC') and x['group'] != 'BỎ' and x['body']:
            base = x['comp'][:-3] + ' CB'
            for y in out:
                if y['comp'] == base and y['group'] != 'BỎ' and y['body'] and \
                   difflib.SequenceMatcher(None, x['body'], y['body']).quick_ratio() > 0.9 and \
                   difflib.SequenceMatcher(None, x['body'], y['body']).ratio() > 0.9:
                    x['notes'].append(f'Trùng câu CB {y["stt"]} – không tính (I.8)'); x['group'] = 'TRÙNG CB'; break
    for x in out: x.pop('body', None)
    for t in tables: t.pop('colmap', None)
    late_ins = [i for i in root.iter(q('ins'), q('moveTo')) if when(i.get(q('date'))) == 'late']
    late = sorted({(i.get(q('date')) or '')[:10] for i in late_ins})
    late_txt = ''.join(x.text or '' for i in late_ins for x in i.iter(q('t')))
    fnotes = []
    if late: fnotes.append(f'Track Changes sau thời hạn ({", ".join(late)}), không tính: ' + late_txt[:80])
    if com is not None:
        cr = parse_xml(com, 'word/comments.xml')
        for c in cr.iter(q('comment')):
            fnotes.append(f'Comment {(c.get(q("date")) or "")[:10]}: ' + ''.join(x.text or '' for x in c.iter(q('t')))[:120])
    return dict(file=path, questions=out, tables=tables, file_notes=fnotes)

if __name__ == '__main__':
    for p in sys.argv[1:]:
        print(json.dumps(analyze(p), ensure_ascii=False))
