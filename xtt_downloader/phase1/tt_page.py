import sys, json, re, requests
UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36'
s=requests.Session(); s.headers['User-Agent']=UA
def item(url):
    r=s.get(url,timeout=30)
    m=re.search(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',r.text,re.S)
    if not m: return None, r.status_code
    d=json.loads(m.group(1))['__DEFAULT_SCOPE__'].get('webapp.video-detail',{})
    return d.get('itemInfo',{}).get('itemStruct'), d.get('statusCode')
if __name__=='__main__':
    for u in sys.argv[1:]:
        it,sc=item(u)
        if not it: print(u,'NOITEM',sc); continue
        ip=it.get('imagePost')
        print(u, 'PHOTO' if ip else 'VIDEO', len(ip['images']) if ip else it['video'].get('duration'))
