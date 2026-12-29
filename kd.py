"""Kiem dem khoi luong chinh sua GlobalSpeak 4 theo Quy dinh v05.
Usage: python3 -I kd.py <docx>... -> in JSON ket qua tung cau (stdout)"""
import sys, re, json, unicodedata
from datetime import datetime, timezone
from lxml import etree
import kd_zip

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
MC = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
def q(t): return '{%s}%s' % (W, t)
STYLES = {}   # styleId -> (basedOn, rPr); nap lai moi lan analyze()
DEFAULT_PSTYLE = [None]
EXPERT = {'9900ff', 'ff00ff'}
BTV = {'0000ff'}
EDIT = EXPERT | BTV
# DECIDED-BY-AGENT (chu so huu co the doi): han = HET NGAY 15/9 gio Viet Nam.
# Moc cat EXCLUSIVE: sau han <=> thoi diem >= 2026-09-16T00:00:00+07:00 (vd. 23:59:59.900 ngay 15/9 VN van trong han).
CUTOFF = '2026-09-16T00:00:00+07:00'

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

CUTOFF_TS = _ts(CUTOFF)

def when(s):
    """None -> 'none' (khong co track change); '' / khong hop le -> 'nodate'; 'in' | 'late' so voi han"""
    if s is None: return 'none'
    d = _ts(s)
    if d is None: return 'nodate'
    return 'late' if d >= CUTOFF_TS else 'in'

def norm(s):
    s = unicodedata.normalize('NFC', s).lower().replace('’', "'").replace('‘', "'")
    return re.sub(r'\s+', ' ', s).strip()

# ---------- run extraction ----------
def run_text(r):
    """chi text TRUC TIEP cua run (khong lay text cua textbox/run long ben trong); tab/xuong dong = khoang trang"""
    out = []
    for x in r:
        if x.tag in (q('t'), q('delText')): out.append(x.text or '')
        elif x.tag in (q('tab'), q('br'), q('cr')): out.append(' ')
        elif x.tag == q('noBreakHyphen'): out.append('-')
    return ''.join(out)

def _nearest(el, tag):
    a = el.getparent()
    while a is not None and a.tag != tag: a = a.getparent()
    return a

def _on(el):
    return el is not None and el.get(q('val'), 'true') not in ('0', 'false')

def rpr_props(rp):
    """thuoc tinh dinh dang CO MAT trong mot w:rPr (khong co = khong ghi de)"""
    d = {}
    if rp is None: return d
    c = rp.find(q('color'))
    if c is not None: d['color'] = (c.get(q('val')) or '').lower()
    ss = [rp.find(q('strike')), rp.find(q('dstrike'))]
    if any(x is not None for x in ss): d['strike'] = any(_on(x) for x in ss)
    v = rp.find(q('vanish'))
    if v is not None: d['vanish'] = _on(v)
    h = rp.find(q('highlight'))
    if h is not None: d['hl'] = h.get(q('val'))
    sh = rp.find(q('shd'))
    if 'hl' not in d and sh is not None and (sh.get(q('fill')) or 'auto').lower() not in ('auto', 'ffffff'):
        d['hl'] = sh.get(q('fill'))
    return d

def style_props(sid, depth=0):
    if not sid or sid not in STYLES or depth > 20: return {}
    based, rp = STYLES[sid]
    d = style_props(based, depth + 1); d.update(rpr_props(rp)); return d

def load_styles(xml):
    STYLES.clear(); DEFAULT_PSTYLE[0] = None
    if xml is None: return
    for s in parse_xml(xml, 'word/styles.xml').iter(q('style')):
        sid = s.get(q('styleId')); b = s.find(q('basedOn'))
        STYLES[sid] = (b.get(q('val')) if b is not None else None, s.find(q('rPr')))
        if s.get(q('type')) == 'paragraph' and s.get(q('default')) in ('1', 'true'): DEFAULT_PSTYLE[0] = sid

def run_info(r):
    """-> dict(t, color, strike, hl, img, nimg, ins, dl) hoac None.
    Dinh dang lay theo TRANG THAI TAI THOI HAN: rPr truc tiep > style ky tu > style doan;
    doi dinh dang (rPrChange) sau han -> dung dinh dang cu."""
    t = run_text(r)
    nimg = sum(1 for el in r.iter(q('drawing'), q('pict')) if _nearest(el, q('r')) is r)
    img = nimg > 0
    if not t and not img:
        return None
    rp = r.find(q('rPr'))
    if rp is not None:
        ch = rp.find(q('rPrChange'))
        if ch is not None and when(ch.get(q('date'))) == 'late':
            rp = ch.find(q('rPr'))      # dinh dang nay duoc ap sau han: tai thoi han van la dinh dang cu
    direct = rpr_props(rp)
    rs = rp.find(q('rStyle')) if rp is not None else None
    p = _nearest(r, q('p')); ppr = p.find(q('pPr')) if p is not None else None
    ps = ppr.find(q('pStyle')) if ppr is not None else None
    eff = style_props(ps.get(q('val')) if ps is not None else DEFAULT_PSTYLE[0])
    eff.update(style_props(rs.get(q('val')) if rs is not None else None))
    eff.update(direct)
    if eff.get('vanish'):
        return None                     # chu an: khong phai noi dung hien thi
    color, strike, hl = eff.get('color'), eff.get('strike'), eff.get('hl')
    ins = dl = None
    row_ins, row_dl = [], []
    p, in_cell = r.getparent(), False
    while p is not None:
        if p.tag == q('tc'): in_cell = True
        if not in_cell:
            if p.tag in (q('ins'), q('moveTo')) and ins is None: ins = p.get(q('date'), '')
            if p.tag in (q('del'), q('moveFrom')) and dl is None: dl = p.get(q('date'), '')
            if p.tag == q('hyperlink') and color in BTV: color = None  # xanh hyperlink khong tinh
        if p.tag == q('tr'):          # chen/xoa CA HANG nam o w:trPr, khong phai ancestor cua run
            ri_, rd_ = row_rev(p)
            if ri_ is not None: row_ins.append(ri_)
            if rd_ is not None: row_dl.append(rd_)
        p = p.getparent()
    if color == '0563c1': color = None
    return dict(t=t, color=color, strike=bool(strike), hl=hl, img=img, nimg=nimg, ins=ins, dl=dl,
                row_ins=row_ins, row_dl=row_dl)

def row_rev(tr):
    """(ngay chen hang, ngay xoa hang) tu w:trPr truc tiep; None = khong co; '' = co nhung khong ngay"""
    pr = tr.find(q('trPr'))
    if pr is None: return None, None
    i, d = pr.find(q('ins')), pr.find(q('del'))
    return (i.get(q('date'), '') if i is not None else None), (d.get(q('date'), '') if d is not None else None)

def row_state(tr):
    """trang thai HANG tai thoi han (tinh ca hang cha neu bang long): 'absent' (chen sau han),
    'deleted' (xoa truoc han / xoa khong ngay), 'present'"""
    ins, dels = [], []
    a = tr
    while a is not None:
        if a.tag == q('tr'):
            i, d = row_rev(a)
            ins.append(when(i)); dels.append(when(d))
        a = a.getparent()
    if 'late' in ins: return 'absent'
    if 'in' in dels or 'nodate' in dels: return 'deleted'
    return 'present'

def classify_run(ri):
    """Trang thai cua run TAI THOI HAN -> ('new'|'old'|'gone'|None, flag).
    None = chua ton tai tai thoi han (chen sau han)."""
    ris = [when(x) for x in ri.get('row_ins', ())]
    rds = [when(x) for x in ri.get('row_dl', ())]
    run_i, run_d = when(ri['ins']), when(ri['dl'])
    allins, alldel = [run_i] + ris, [run_d] + rds
    # ton tai tai han: moi lop chen (run + cac hang) phai truoc han; da xoa: bat ky lop xoa nao truoc han
    wi = 'late' if 'late' in allins else 'nodate' if 'nodate' in allins else 'in' if 'in' in allins else 'none'
    wd = 'in' if 'in' in alldel else 'nodate' if 'nodate' in alldel else 'late' if 'late' in alldel else 'none'
    # mau thuan: run chen truoc han trong hang chen sau han, hoac run xoa sau han trong hang da xoa truoc han
    conflict = ('late' in ris and run_i == 'in') or ('in' in rds and run_d == 'late')
    if wi == 'late':
        return None, ('conflict' if conflict else 'ins_late')   # them sau thoi han: coi nhu khong co
    flag = 'conflict' if conflict else 'nodate' if 'nodate' in (wi, wd) else None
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

STT_START = re.compile(r'^\W*(?:câu|stt)?\s*\d+')

def cell_text(tc, states=('old', 'new')):
    """chu cua o theo trang thai TAI THOI HAN (mac dinh: chu nhin thay tai han). Khong dung XML tho."""
    out = []
    for ri in cell_runs(tc):
        if ri.get('br'): out.append(' ')
        elif classify_run(ri)[0] in states: out.append(ri['t'])
    return re.sub(r'\s+', ' ', ''.join(out)).strip()

def para_text(p):
    """chu cua doan CON HIEN TAI THOI HAN (bo chu xoa/gach trong han, chu chen sau han)"""
    out = []
    for r in p.iter(q('r')):
        if _nearest(r, q('p')) is not p: continue
        ri = run_info(r)
        if ri and classify_run(ri)[0] in ('old', 'new'): out.append(ri['t'])
    return ''.join(out)

def para_live(p):
    """doan co noi dung ton tai tai thoi han"""
    return bool(para_text(p).strip())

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
            if _nearest(r, q('p')) is not p: continue   # run cua textbox: duoc dem o doan cua chinh no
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
    seq = []   # nhu segs nhung giu ca ranh gioi doan/o (br) de ghep chu dung
    flags_pre = []
    for cells in rows:
        for gcol, tc, vcont in cells:
            if vcont: continue
            col = colmap.get(gcol, 'disp')
            for ri in cell_runs(tc):
                if ri.get('br'): seq.append((col, ri, None)); continue
                st, flag = classify_run(ri)
                if flag == 'nodate' and 'Track Changes không có ngày – cần xác minh' not in flags_pre: flags_pre.append('Track Changes không có ngày – cần xác minh')
                if flag == 'conflict' and 'Track Changes hàng/chữ mâu thuẫn – cần xác minh' not in flags_pre: flags_pre.append('Track Changes hàng/chữ mâu thuẫn – cần xác minh')
                if st: segs.append((col, ri, st)); seq.append((col, ri, st))
    def chars(pred):
        return sum(len(re.sub(r'\s', '', ri['t'])) for c, ri, st in segs if pred(c, ri, st))
    def text(pred):
        # run la manh tuy y cua Word ("R"+"ead"): ghep KHONG chen dau cach; chi doan/o moi la ranh gioi
        out = [' ' if ri.get('br') else ri['t'] for c, ri, st in seq if ri.get('br') or pred(c, ri, st)]
        return re.sub(r'\s+', ' ', ''.join(out)).strip()
    content = lambda ri: bool(ri['t'].strip()) or ri['img']
    stt_old = text(lambda c, ri, st: c == 'stt' and st != 'new')
    stt_new = text(lambda c, ri, st: c == 'stt' and st != 'gone')
    stt_live = re.sub(r'\D', ' ', re.sub(r'\(.*?\)', '', stt_new)).split()
    stt_struck = re.sub(r'\(.*?\)', '', text(lambda c, ri, st: c == 'stt' and st == 'gone')).strip()
    body = lambda c: c != 'stt'
    live = chars(lambda c, ri, st: body(c) and st != 'gone')
    gone = chars(lambda c, ri, st: body(c) and st == 'gone')
    notes, flags = [], list(flags_pre)
    res = dict(comp=comp, stt=stt_new or stt_old, group=None, notes=notes, flags=flags,
               act=text(lambda c, ri, st: c == 'act' and st != 'gone')[:60], nrows=len(rows),
               # noi dung de so trung CB/NC: khong tinh lenh (lenh giong nhau khong co nghia cau giong nhau)
               body=re.sub(r'\W+', '', norm(text(lambda c, ri, st: c not in ('stt', 'act') and st != 'gone'))))
    if not segs:
        return None
    # cau bo: khong con noi dung (hoac STT bi gach va toan bo noi dung gach)
    is_img = lambda c, ri: ri['img'] or is_media(ri, c) == 'img'   # hinh that hoac mo ta hinh (cot hinh / to xanh la)
    img_live = sum(1 for c, ri, st in segs if body(c) and ri['img'] and st != 'gone')
    img_gone = any(body(c) and ri['img'] and st == 'gone' for c, ri, st in segs)
    if live == 0 and img_live == 0 and (gone or stt_struck or img_gone):
        res.update(group='BỎ', stt=stt_old); return res
    if stt_struck and not stt_live:
        flags.append('STT bị gạch nhưng nội dung còn – cần xác minh câu bỏ hay giữ')
    newsegs = [(c, ri) for c, ri, st in segs if st == 'new' and body(c) and content(ri)]
    gonesegs = [(c, ri) for c, ri, st in segs if st == 'gone' and body(c) and content(ri)]   # doi xung voi newsegs
    ch_text = any(is_media(ri, c) is None for c, ri in newsegs + gonesegs)
    ch_media = any(is_media(ri, c) for c, ri in newsegs + gonesegs)
    stt_changed = bool(stt_struck and stt_live) or bool(any(c == 'stt' and st == 'new' and ri['t'].strip() for c, ri, st in segs) and stt_old)
    colors = {ri['color'] for c, ri, st in segs if st == 'new' and ri['color']}
    if colors & BTV: notes.append('BTV tự sửa')
    if any(ri['ins'] and st == 'new' and ri['color'] not in EDIT for c, ri, st in segs): notes.append('Track Changes')
    if not (newsegs or gonesegs or stt_changed):
        res.update(group='KHÔNG SỬA'); return res
    # --- MOI ---
    A = chars(lambda c, ri, st: body(c) and st == 'new')   # moi = to mau HOAC Track Changes trong han (cung dinh nghia voi newsegs)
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
    act_old = text(lambda c, ri, st: c == 'act' and st != 'new')
    act_new = text(lambda c, ri, st: c == 'act' and st != 'gone')
    act_changed = any(c == 'act' for c, ri in newsegs + gonesegs)
    vo, vn = tags(act_old, VERBS), tags(act_new, VERBS)
    mo, mn = tags(act_old, MODES), tags(act_new, MODES)
    au_old = chars(lambda c, ri, st: c == 'audio' and st != 'new')
    au_new = chars(lambda c, ri, st: c == 'audio' and st != 'gone')
    img_old = any(is_img(c, ri) and st != 'new' for c, ri, st in segs if body(c))
    img_new = any(is_img(c, ri) and st != 'gone' for c, ri, st in segs if body(c))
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

STT_HEADER = re.compile(r'^(\d+\s*)?(câu|stt)$')    # o tieu de cot STT: "STT", "Câu", "2 Câu", "8 câu" (khong phai "Câu 1")

def header_map(cells, states=('old', 'new')):
    """Nhan dien MOT hang tieu de cot. Tra (colmap | None, so cau ghi o tieu de | None).
    Dung chung cho: bang moi, quyet dinh tiep noi bang, va hang tieu de lap giua bang."""
    m, expect = {}, None
    for gcol, tc, _ in cells:
        ht = norm(cell_text(tc, states))
        for k, rx in HEAD_KEYS:
            if re.search(rx, ht) and k not in m.values(): m[gcol] = k; break
        mm = re.match(r'(\d+)\s*câu', ht)
        if mm: expect = int(mm.group(1))
    if 'stt' not in m.values() and ('disp' in m.values() or 'audio' in m.values()) and len(cells) >= 2:
        empt = [g for g, tc, _ in cells if g not in m and not cell_text(tc, states)]
        if empt and empt[0] == cells[0][0]:
            m[empt[0]] = 'stt'
            if len(empt) > 1 and empt[1] == cells[1][0]: m[empt[1]] = 'act'
    ok = 'stt' in m.values() and set(m.values()) & {'disp', 'act', 'img', 'word'}
    return (m if ok else None), expect

def is_header_row(cells, states=('old', 'new')):
    """Hang tieu de THAT (chat hon header_map): o STT phai dung dang tieu de (STT/Câu/"N Câu"), khong phai so cau."""
    m, _ = header_map(cells, states)
    if m is None: return False
    for g, tc, _ in cells:
        if m.get(g) == 'stt':
            return bool(STT_HEADER.match(norm(cell_text(tc, states))))   # o STT rong: khong du chung cu la tieu de
    return False

def has_header(tbl):
    rows = [tr for tr in tbl.findall(q('tr')) if row_state(tr) == 'present'][:4]   # hang khong ton tai khong lam header
    for tr in rows:
        ks = set()
        tcs = tr.findall(q('tc'))
        for tc in tcs:
            ht = norm(cell_text(tc))
            for k, rx in HEAD_KEYS:
                if re.search(rx, ht): ks.add(k); break
        if 'stt' in ks and ks & {'disp', 'act', 'img', 'word'}: return True
        if ('disp' in ks or 'audio' in ks) and tcs and not cell_text(tcs[0]): return True
    return False

def unwrap(root):
    """Go bo w:sdt / w:customXml / w:smartTag, giu noi dung ben trong (tranh bo sot hang/bang)."""
    changed = True
    while changed:
        changed = False
        for ac in list(root.iter('{%s}AlternateContent' % MC)):
            # Word luu 2 ban cua cung doi tuong (Choice + Fallback): chi giu 1 ban, tranh dem doi chu/hinh
            par = ac.getparent()
            if par is None: continue
            src = ac.find('{%s}Choice' % MC)
            if src is None: src = ac.find('{%s}Fallback' % MC)
            i = par.index(ac)
            for k in reversed(list(src) if src is not None else []): par.insert(i, k)
            par.remove(ac); changed = True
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

def read_bounded(path, lim=None):
    """doc file DOCX MOT lan, co gioi han kich thuoc (khong doc nguyen file khong gioi han)"""
    lim = lim or kd_zip.limits()
    with open(path, 'rb') as fh:
        data = fh.read(lim['docx'] + 1)
    if len(data) > lim['docx']: raise kd_zip.DocxError(f'{path}: > giới hạn docx {lim["docx"]}')
    return data

def analyze(src):
    """src: duong dan hoac bytes (snapshot da xac minh hash). Giai nen dung 1 lan qua kd_zip."""
    data = src if isinstance(src, (bytes, bytearray)) else read_bounded(src)
    path = src if isinstance(src, str) else '<bytes>'
    parts = kd_zip.read_docx(bytes(data))
    doc = parts['word/document.xml']
    com = parts.get('word/comments.xml')
    sty = parts.get('word/styles.xml')
    load_styles(sty)
    root = unwrap(parse_xml(doc, 'word/document.xml'))
    tnotes = []   # ghi chu cap bang: dong/bang bi bo qua (khong duoc im lang)
    body = root.find(q('body'))
    out, tables = [], []
    st = dict(comp=None, sub='')
    def walk(elems):
        comp, sub = st['comp'], st['sub']
        for el in elems:
            if el.tag == q('p'):
                t = norm(para_text(el))
                if not t or not para_live(el): continue
                is_comp = False
                for rx, name in COMP_RULES:
                    if re.search(rx, t) and len(t) < 120:
                        comp, sub, is_comp = name, '', True; break
                hd = re.match(r'^\W*(\d+(\.\d+)*\.?\s*)?(bộ\b|cb\b|nc\b|nâng cao|cơ bản)', t)  # chi tieu de, bo dong "Lay cau CB..."
                if hd or is_comp:   # muc do co the nam ngay tren dong tieu de hop phan ("Quiz – Nâng cao")
                    m = re.search(r'nâng cao|\bnc\b|cơ bản|\bcb\b', t[:40])
                    if m: sub = 'NC' if m.group(0) in ('nâng cao', 'nc') else 'CB'
            elif el.tag == q('tbl'):
                if el.find('.//' + q('tc') + '//' + q('tbl')) is not None and not has_header(el):
                    st['comp'], st['sub'] = comp, sub
                    for tr in el.findall(q('tr')):
                        if row_state(tr) == 'absent': continue          # hang chen sau han: khong ton tai
                        for tc in tr.findall(q('tc')): walk(list(tc))
                    comp, sub = st['comp'], st['sub']
                    continue
                trs = [tr for tr in el.iter(q('tr')) if (tr.getparent() is el or tr.getparent().getparent() is el)
                       and row_state(tr) != 'absent']                  # loai hang chen sau han TRUOC moi buoc
                colmap, expect, qrows, qs, pre = None, None, [], [], []
                vm = {}   # gridcol -> o goc (vMerge restart) gan nhat cua cot
                present = [tr for tr in trs if row_state(tr) == 'present']
                # ca bang da bi xoa truoc han (vd. hang layout cha bi xoa): doc tieu de CU chi de ghi record BO,
                # moi noi dung deu 'gone' nen khong co gi duoc tinh song
                whole_deleted = bool(trs) and not present
                hstates = ('old', 'new', 'gone') if whole_deleted else ('old', 'new')
                first = row_cells(present[0]) if present else []
                ft = norm(cell_text(first[0][1])) if first else ''     # chu thay tai han, khong phai XML tho
                c = (comp or '?') + (f' {sub}' if sub and comp in ('Quiz', "Let's read/listen") else '')
                # Tiep noi bang (bang bi tach khong co tieu de): CHI khi hang song dau tien KHONG phai tieu de that
                # (cung ham nhan dien tieu de voi bang moi) va DUNG hop phan + muc do (so sanh day du, khong startswith).
                # Bang co tieu de moi (vd. "2 Câu | Hoạt động | Câu hỏi") luon la bang rieng; hang tieu de bi bo qua.
                if (tables and tables[-1].get('colmap') and STT_START.match(ft) and tables[-1]['comp'] == c
                        and not is_header_row(first)):
                    colmap = tables[-1]['colmap']; cont = tables[-1]
                else: cont = None
                for tr in trs:
                    cells = row_cells(tr)
                    rstate = row_state(tr)
                    if colmap is None:
                        if rstate != 'present' and not whole_deleted: continue   # hang da xoa/khong ton tai khong lam header
                        m, ex = header_map(cells, hstates)
                        if ex is not None: expect = ex
                        if m is not None: colmap = m
                        continue
                    # hang tieu de THAT o giua bang (vd. "8 Câu | Hoạt động | Câu hỏi" lap lai): khong phai cau hoi
                    hst = ('old', 'new') if rstate == 'present' else ('old', 'new', 'gone')
                    if is_header_row(cells, hst):
                        tnotes.append(f'{comp or "?"}: dòng tiêu đề lặp giữa bảng không tính là câu – cần xác minh')
                        continue
                    # live check: row inserted after deadline?
                    if not any(classify_run(ri)[0] for _, tc, v in cells for ri in cell_runs(tc) if not ri.get('br')):
                        continue
                    stt_cell = [tc for g, tc, v in cells if colmap.get(g) == 'stt' and not v]
                    stt_live = ' '.join(cell_text(tc) for tc in stt_cell).strip()           # STT thay tai han
                    stt_gone = ' '.join(cell_text(tc, ('gone',)) for tc in stt_cell).strip() # STT da xoa/gach truoc han
                    # cau moi: STT song bat dau bang so; hoac STT bi xoa het (record BO / co canh bao) – khong dung XML tho
                    starts = STT_START.match(norm(stt_live)) or (not stt_live and STT_START.match(norm(stt_gone)))
                    if starts and rstate == 'present':
                        # DECIDED-BY-AGENT: o (vd. lenh) gop doc qua nhieu cau thuoc VE MOI cau no phu,
                        # nen sua o do tinh cho tung cau (truoc day chi cau dau tien).
                        # Chi cau con TON TAI tai han moi ke thua o goc: hang da xoa/khong ton tai khong duoc
                        # "hoi sinh" bang noi dung song cua o goc (giu record BO cua chinh no).
                        cells = [(g, vm[g], False) if v and g in vm and colmap.get(g) != 'stt' else (g, tc, v) for g, tc, v in cells]
                    for g, tc, v in cells:
                        if v: continue
                        if rstate == 'present': vm[g] = tc
                        else: vm.pop(g, None)                    # hang da xoa khong duoc lam goc vMerge
                    if starts:      # cau moi = o STT bat dau bang so (ke ca co ghi chu dai)
                        if qrows: qs.append(qrows)
                        qrows = [cells]
                    elif qrows:
                        qrows.append(cells)
                    else:
                        pre.append(cells)                    # dong truoc cau 1 (vi du/huong dan): khong phai cau
                if qrows: qs.append(qrows)
                if colmap is None:
                    nnum = sum(1 for tr in trs if (rc := row_cells(tr)) and STT_START.match(norm(cell_text(rc[0][1]))))
                    if nnum: tnotes.append(f'{c}: bảng có {nnum} dòng đánh số nhưng không nhận diện được cột (STT/câu hỏi) – bỏ qua, cần xác minh')
                    continue
                if pre: tnotes.append(f'{c}: {len(pre)} dòng trước câu đầu tiên (không có STT) không tính – cần xác minh')
                n = 0
                for rows in qs:
                    r = analyze_question(rows, c, colmap)
                    if r:
                        out.append(r); n += r['group'] != 'BỎ'
                if cont:
                    cont['counted'] += n
                    if qs: cont.setdefault('joined', []).append(''.join(cell_text(tc) for g, tc, v in qs[0][0])[:3])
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
    fnotes = list(tnotes)
    if late: fnotes.append(f'Track Changes sau thời hạn ({", ".join(late)}), không tính: ' + late_txt[:80])
    if com is not None:
        cr = parse_xml(com, 'word/comments.xml')
        for c in cr.iter(q('comment')):
            fnotes.append(f'Comment {(c.get(q("date")) or "")[:10]}: ' + ''.join(x.text or '' for x in c.iter(q('t')))[:120])
    return dict(file=path, questions=out, tables=tables, file_notes=fnotes)

if __name__ == '__main__':
    for p in sys.argv[1:]:
        print(json.dumps(analyze(p), ensure_ascii=False))
