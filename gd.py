import sys,json,os
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import kd_manifest as km
from google.oauth2 import service_account
from googleapiclient.discovery import build
KEY=os.path.join(os.path.dirname(os.path.abspath(__file__)),'service_account.json')  # dat file key canh script (khong commit: .gitignore)
cr=service_account.Credentials.from_service_account_file(KEY,scopes=['https://www.googleapis.com/auth/drive.readonly'])
S=build('drive','v3',credentials=cr,cache_discovery=False)
def ls(fid,path=''):
    tok=None
    while True:
        r=S.files().list(q=f"'{fid}' in parents and trashed=false",fields='nextPageToken,files(id,name,mimeType,version,modifiedTime,md5Checksum,size)',pageSize=1000,pageToken=tok,supportsAllDrives=True,includeItemsFromAllDrives=True).execute()
        for f in r['files']:
            p=path+'/'+f['name']
            if f['mimeType'].endswith('folder'): yield from ls(f['id'],p)
            else: yield {**f,'path':p}
        tok=r.get('nextPageToken')
        if not tok: break
if __name__=='__main__':
    fs=list(ls(sys.argv[1]))
    km.atomic_write_json('files.json',fs)   # listing rieng: mkstemp 0600 + fsync + replace + fsync thu muc; co version Drive
    import collections; print(len(fs), collections.Counter(f['mimeType'] for f in fs))
    for f in fs[:40]: print(f['path'], f['modifiedTime'][:10])
