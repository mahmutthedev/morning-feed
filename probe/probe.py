"""Throwaway: what loads from GitHub's servers. Never merged."""
import sys, json, time, urllib.parse
sys.path.insert(0, ".")
from datetime import datetime
from morning_feed import youtube as y, feeds as f
from morning_feed.dates import utc_now
now = utc_now()
H = """anthropic-ai claude OpenAI GoogleDeepMind Google GoogleDevelopers DwarkeshPatel LatentSpaceTV NoPriorsPodcast lexfridman LennysPodcast ycombinator sequoiacapital RedpointAI howiaipodcast EveryInc aiDotEngineer MachineLearningStreetTalk CognitiveRevolutionPodcast hardfork a16z pragmaticengineer GregIsenberg Alex.kantrowitz TBPNLive TheMADPodcast PeterDiamandis AIDailyBrief aiexplained-official cursor_ai machinegodspod mattpocockuk indydevdan ColeMedin AndrejKarpathy t3dotgg matthew_berman mreflow NateBJones CatherineWu""".split()
print("== channels")
for h in H:
    try:
        p = y.parse_channel_page(y.fetch_page("https://www.youtube.com/@%s/videos" % h), now)
        print("OK", h, "|", p["name"], "|", p["channel_id"], "|", p["subscribers"], "|", len(p["videos"]))
        for v in p["videos"][:4]: print("     ", v.get("published"), v.get("views"), v["id"], v["title"][:95])
    except Exception as e: print("NO", h, e)
    time.sleep(1)
print("== video id seen in any channel page is checked by hand from the lists above")
print("== search, newest first")
Q = ["Boris Cherny", "Boris Cherny Claude Code interview", "Dario Amodei interview", "Sam Altman interview", "Andrej Karpathy", "Demis Hassabis interview", "Thariq Shihipar", "Cat Wu", "vtI-k9Zt_LI"]
def walk(n, out):
    if isinstance(n, dict):
        r = n.get("videoRenderer")
        if isinstance(r, dict):
            out.append((y._text(r.get("publishedTimeText")), y._text(r.get("lengthText")), y._text(r.get("viewCountText")), r.get("videoId"), y._text(r.get("ownerText")), y._text(r.get("title"))[:90])); return
        for v in n.values(): walk(v, out)
    elif isinstance(n, list):
        for v in n: walk(v, out)
for q in Q:
    for sp in ("CAI%3D", "EgIIAw%3D%3D"):   # newest first; this week by relevance
        try:
            t = y.fetch_page("https://www.youtube.com/results?search_query=%s&sp=%s" % (urllib.parse.quote_plus(q), sp)).decode("utf-8", "replace")
            m = y._DATA_START.search(t); d, _ = json.JSONDecoder().raw_decode(t, m.end()); out = []; walk(d, out)
            print("--", q, sp, len(out))
            for r in out[:10]: print("     ", r)
        except Exception as e: print("NO", q, sp, type(e).__name__, e)
        time.sleep(1.5)
print("== feeds")
F = json.load(open("probe/feeds.json"))
for u in F:
    try:
        data = f.fetch_url(u, timeout=20)
        items = f.parse_feed(data, {"name": u, "url": u, "section": "articles"}, now)
        print("OK", u, len(items), "|", items[0]["published"], items[0]["title"][:90])
    except Exception as e: print("NO", u, str(e)[:120])
