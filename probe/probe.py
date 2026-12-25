"""Throwaway: what loads from GitHub's servers. Never merged."""
import sys, json, time, re
sys.path.insert(0, ".")
from morning_feed import youtube as y, feeds as f
from morning_feed.dates import utc_now
now = utc_now()
for h in "nicksaraev nateherk RoboNuggets ai-gptworkshop BenAI92 simonscrapes anthropic-ai claude LatentSpacePod CleoAbram RyanLPeterman PeterYangYT hyperfixation AIEngineerSummit".split():
    try:
        t = y.fetch_page("https://www.youtube.com/@%s/videos" % h).decode("utf-8", "replace")
        m = y._DATA_START.search(t); d, _ = json.JSONDecoder().raw_decode(t, m.end())
        meta = d["metadata"]["channelMetadataRenderer"]
        p = y.parse_channel_page(t.encode(), now)
        print("CH", h, "|", meta.get("title"), "|", meta.get("externalId"), "|", p["subscribers"], "|", p["videos"][:1], "|", " ".join(meta.get("description", "").split())[:400])
    except Exception as e: print("NO", h, type(e).__name__, e)
    time.sleep(1)
t = y.fetch_page("https://www.youtube.com/results?search_query=Boris+Cherny&sp=EgIIAw%3D%3D").decode("utf-8", "replace")
m = y._DATA_START.search(t); d, _ = json.JSONDecoder().raw_decode(t, m.end())
found = []
def walk(n):
    if isinstance(n, dict):
        if "videoRenderer" in n: found.append(n["videoRenderer"]); return
        for v in n.values(): walk(v)
    elif isinstance(n, list):
        for v in n: walk(v)
walk(d)
for r in found: print("BADGE", y._text(r.get("ownerText")), [b.get("metadataBadgeRenderer", {}).get("style") for b in r.get("ownerBadges", [])], [x for x in y._strings(r.get("ownerText")) if x.startswith("/@")][:1])
r = found[0]; r.pop("menu", None); print(json.dumps(r)[:3500])
for u in ["https://hnrss.org/newest?points=200&count=100", "https://hnrss.org/newest?points=200&count=50", "https://hnrss.org/frontpage?points=200"]:
    try:
        items = f.parse_feed(f.fetch_url(u, timeout=20), {"name": u, "url": u, "section": "articles"}, now)
        print("OK", u, len(items), items[0]["published"], items[-1]["published"])
    except Exception as e: print("NO", u, e)
