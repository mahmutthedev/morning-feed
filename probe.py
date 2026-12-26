import json,re,time,urllib.request
from morning_feed import youtube as Y, talks
from morning_feed.dates import utc_now
now=utc_now()
def post(url,body):
    r=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json","User-Agent":Y.BROWSER,"Cookie":"CONSENT=YES+1; SOCS=CAI","X-Youtube-Client-Name":"1","X-Youtube-Client-Version":body["context"]["client"]["clientVersion"]})
    return json.loads(urllib.request.urlopen(r,timeout=30).read())
def tok(n,out):
    if isinstance(n,dict):
        if "continuationCommand" in n: out.append(n["continuationCommand"].get("token"))
        for v in n.values(): tok(v,out)
    elif isinstance(n,list):
        for v in n: tok(v,out)
for h in ["nateherk","nicksaraev","RoboNuggets","ai-gptworkshop","BenAI92","simonscrapes"]:
    t=time.time()
    d=Y.fetch_page("https://www.youtube.com/@%s/videos"%h); text=d.decode("utf8","replace")
    ver=re.search(r'"INNERTUBE_CLIENT_VERSION":"([^"]+)"',text).group(1)
    m=Y._DATA_START.search(text); init,_=json.JSONDecoder().raw_decode(text,m.end())
    vids=[];Y._walk(init.get("contents"),vids,now); toks=[];tok(init.get("contents"),toks)
    seen={v["id"] for v in vids}; pages=0
    try:
        while toks and pages<60:
            r=post("https://www.youtube.com/youtubei/v1/browse?prettyPrint=false",{"context":{"client":{"clientName":"WEB","clientVersion":ver,"hl":"en","gl":"US"}},"continuation":toks[-1]})
            new=[];Y._walk(r,new,now); toks=[];tok(r.get("onResponseReceivedActions"),toks); pages+=1
            n=len(seen); seen|={v["id"] for v in new}; vids+=new
            if len(seen)==n: break
            time.sleep(.3)
    except Exception as e: print("ERR",h,repr(e))
    print(h,len(seen),"pages",pages,"last",vids[-1],"%.1fs"%(time.time()-t))
for sp in ["EgIIBA%3D%3D","CAMSBAgEEAE%3D","EgQIBBAB","CAMSBAgDEAE%3D","EgQIAxAB"]:
    for q in ["claude code 3d animation","ai agent for small business","make money with claude"]:
        try:
            rows=talks.parse_search(Y.fetch_page("https://www.youtube.com/results?search_query=%s&sp=%s"%(q.replace(" ","+"),sp)),now)
            print(sp,q,len(rows),[(r["views"],r["handle"],r["title"][:40],(r["published"] or "")[:10]) for r in rows[:4]])
        except Exception as e: print(sp,q,repr(e))
try: print(urllib.request.urlopen("https://suggestqueries.google.com/complete/search?client=firefox&ds=yt&q=claude+code",timeout=20).read()[:600])
except Exception as e: print(repr(e))
t=time.time();ok=0
for i in range(60):
    try: talks.parse_search(Y.fetch_page("https://www.youtube.com/results?search_query=ai+tools+%d&sp=EgQIBBAB"%i),now); ok+=1
    except Exception as e: print(i,repr(e)); break
print("volume",ok,time.time()-t)
