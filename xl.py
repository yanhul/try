import json,re,collections
from openpyxl import Workbook
from openpyxl.styles import Font,PatternFill,Alignment
from openpyxl.utils import get_column_letter
res=json.load(open('g4_res.json'))
SUA=['SỬA Text','SỬA Hình ảnh/Audio','SỬA Text + Hình ảnh/Audio','MỚI','THAY DẠNG']
def meta(r):
    n=r['name']; hk='HK1' if '/HK 1/' in r['path'] else 'HK2'
    m=re.search(r'review\s*(\d)',n,re.I)
    if m: return hk,f'Review {m.group(1)}','',100+int(m.group(1))
    u=int(re.search(r'U\s*(\d+)',n).group(1)); l=re.search(r'L\s*(\d)',n).group(1)
    return hk,f'Unit {u}',f'L{l}',u*10+int(l)
res.sort(key=lambda r:meta(r)[3])
wb=Workbook(); H=Font(bold=True,color='FFFFFF'); F=PatternFill('solid',fgColor='4F2A84')
def sheet(name,head,rows,w=None):
    ws=wb.create_sheet(name); ws.append(head)
    for c in ws[1]: c.font=H; c.fill=F; c.alignment=Alignment(wrap_text=True,vertical='center')
    for r in rows: ws.append(r)
    ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
    for i,_ in enumerate(head,1): ws.column_dimensions[get_column_letter(i)].width=(w or {}).get(i,14)
    return ws
det=[]; agg=collections.defaultdict(collections.Counter)
for r in res:
    hk,unit,les,_=meta(r)
    for x in r['questions']:
        g=x['group']
        det.append([x.get('qid',''),hk,unit,les,x['comp'],x['stt'],g,x.get('ty_le_viet_moi'),x.get('ty_le_bi_xoa'),'; '.join(x['notes']),'; '.join(x['flags']),r['name']])
        for key in [('file',hk,unit,les,x['comp']),('lesson',hk,unit,les),('unit',hk,unit),('hk',hk),('all',)]:
            c=agg[key]
            if g=='BỎ': c['bo']+=1; continue
            if g=='TRÙNG CB': c['trung']+=1; continue
            c['tong']+=1
            if g in SUA: c['sua']+=1; c[g]+=1
            if 'BTV tự sửa' in x['notes']: c['btv']+=1
            if x['flags']: c['xm']+=1
HEAD=['(1) Tổng số câu','(2) Tổng câu sửa','(3) Chỉ sửa Text','(4) Chỉ sửa Hình/Audio','(5) Sửa Text + Hình/Audio','MỚI','THAY DẠNG','Câu bỏ (gạch)','NC trùng CB (không tính)','BTV tự sửa','Cần xác minh']
def vals(c): return [c['tong'],c['sua'],c['SỬA Text'],c['SỬA Hình ảnh/Audio'],c['SỬA Text + Hình ảnh/Audio'],c['MỚI'],c['THAY DẠNG'],c['bo'],c['trung'],c['btv'],c['xm']]
wb.remove(wb.active)
sheet('Theo Lesson',['HK','Unit','Lesson']+HEAD,[list(k[1:])+vals(c) for k,c in agg.items() if k[0]=='lesson'])
sheet('Theo Unit',['HK','Unit']+HEAD,[list(k[1:])+vals(c) for k,c in agg.items() if k[0]=='unit']+[[k[1],'TỔNG HK']+vals(c) for k,c in agg.items() if k[0]=='hk']+[['','TỔNG LỚP 4']+vals(agg[('all',)])])
sheet('Theo hợp phần',['HK','Unit','Lesson','Hợp phần']+HEAD,[list(k[1:])+vals(c) for k,c in agg.items() if k[0]=='file'])
sheet('Chi tiết',['ID câu','HK','Unit','Lesson','Hợp phần','STT','Phân loại','Tỷ lệ viết mới %','Tỷ lệ bị xóa %','Ghi chú','Cần xác minh','File'],det,{1:24,10:40,11:50,12:28})
chk=[]
for r in res:
    hk,unit,les,_=meta(r)
    for t in r['tables']:
        if t['expect'] and t['expect']!=t['counted']: chk.append([unit,les,t['comp'],t['expect'],t['counted'],'Số câu ghi ở tiêu đề khác số câu đếm được'])
    for n in r.get('file_notes',[]): chk.append([unit,les,'','','',n])
    for n in r.get('stt_dup',[]): chk.append([unit,les,n.split(' STT')[0],'','','STT trùng trong cùng hợp phần – nghi tách/gán sai bộ câu (CB/NC): '+n])
xm=[[q.get('qid',''),meta(r)[1],meta(r)[2],q['comp'],q['stt'],q['group'],fl] for r in res for q in r['questions'] for fl in q['flags']]
sheet('Cần xác minh',['ID câu','Unit','Lesson','Hợp phần','STT','Phân loại tạm','Lý do'],xm,{1:30,7:90})
sheet('Kiểm tra',['Unit','Lesson','Hợp phần','Số câu tiêu đề','Số câu đếm','Ghi chú'],chk,{6:90})
# bat bien
c=agg[('all',)]
assert c['sua']==sum(c[g] for g in SUA)
nk=sum(1 for r in res for q in r['questions'] if q['group']=='KHÔNG SỬA')
assert c['tong']==c['sua']+nk, 'tong != sua + khong sua'
assert sum(agg[k]['tong'] for k in agg if k[0]=='lesson')==c['tong']
assert len({q['qid'] for r in res for q in r['questions']})==sum(len(r['questions']) for r in res)
print(dict(zip(HEAD,vals(c))))
import sys; wb.save(sys.argv[1] if len(sys.argv)>1 else 'KiemDem_GS4.xlsx')   # chi luu sau khi qua het bat bien
for k in sorted(k for k in agg if k[0]=='hk'): print(k, vals(agg[k]))
print(len(chk))
