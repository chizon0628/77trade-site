import sys, json, concurrent.futures as cf
from gallery_dl import config, job
import yt_dlp
def info(url):
    try:
        with yt_dlp.YoutubeDL({'quiet':True,'no_warnings':True,'skip_download':True}) as y:
            j=y.extract_info(url, download=False, process=False)
        return url, 'video', j.get('duration')
    except Exception as e:
        return url, 'ERR', str(e)[:120]
urls=[l.strip() for l in open(sys.argv[1]) if l.strip()]
with cf.ThreadPoolExecutor(4) as ex:
    for r in ex.map(info, urls): print(*r)
