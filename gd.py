import sys,json
from google.oauth2 import service_account
from googleapiclient.discovery import build
KEY='service_account.json'  # dat file key canh script
cr=service_account.Credentials.from_service_account_file(KEY,scopes=['https://www.googleapis.com/auth/drive.readonly'])
S=build('drive','v3',credentials=cr,cache_discovery=False)
def ls(fid,path=''):
    tok=None
    while True:
        r=S.files().list(q=f"'{fid}' in parents and trashed=false",fields='nextPageToken,files(id,name,mimeType,modifiedTime,size)',pageSize=1000,pageToken=tok,supportsAllDrives=True,includeItemsFromAllDrives=True).execute()
        for f in r['files']:
            p=path+'/'+f['name']
            if f['mimeType'].endswith('folder'): yield from ls(f['id'],p)
            else: yield {**f,'path':p}
        tok=r.get('nextPageToken')
        if not tok: break
if __name__=='__main__':
    fs=list(ls(sys.argv[1])); json.dump(fs,open('files.json','w'),ensure_ascii=False,indent=0)
    import collections; print(len(fs), collections.Counter(f['mimeType'] for f in fs))
    for f in fs[:40]: print(f['path'], f['modifiedTime'][:10])
