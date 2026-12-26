"""Temporary: can comments be read from GitHub?"""
import base64, json, re, urllib.request
from morning_feed import youtube, radar
IDS = ["RdjbXyLUr1k", "YoelL2bbiiI", "oEu-pVEZcX4"]
page = youtube.fetch_page("https://www.youtube.com/@nateherk/videos").decode("utf-8", "replace")
ver = re.search(r'"INNERTUBE_CLIENT_VERSION":"([^"]+)"', page).group(1)
vis = re.search(r'"visitorData":"([^"]+)"', page)
ctx = {"client": {"clientName": "WEB", "clientVersion": ver, "hl": "en", "gl": "US"}}
if vis: ctx["client"]["visitorData"] = json.loads('"%s"' % vis.group(1))
def tokens(n, out):
    if isinstance(n, dict):
        if isinstance(n.get("continuationCommand"), dict): out.append(n["continuationCommand"].get("token"))
        for v in n.values(): tokens(v, out)
    elif isinstance(n, list):
        for v in n: tokens(v, out)
    return out
def comments(n, out):
    if isinstance(n, dict):
        if "commentEntityPayload" in n:
            c = n["commentEntityPayload"]; out.append((c.get("toolbar", {}).get("likeCountNotliked"), c.get("properties", {}).get("content", {}).get("content", "")[:90]))
        for v in n.values(): comments(v, out)
    elif isinstance(n, list):
        for v in n: comments(v, out)
    return out
for vid in IDS:
    try:
        r = radar.post_json("https://www.youtube.com/youtubei/v1/next?prettyPrint=false", {"context": ctx, "videoId": vid})
        sections = [s["itemSectionRenderer"] for s in r.get("contents", {}).get("twoColumnWatchNextResults", {}).get("results", {}).get("results", {}).get("contents", []) if "itemSectionRenderer" in s]
        t = [x for s in sections if s.get("sectionIdentifier") == "comment-item-section" for x in tokens(s, [])]
        print(vid, "next ok", list(r)[:8], [s.get("sectionIdentifier") for s in sections], len(t))
        if t:
            c = radar.post_json("https://www.youtube.com/youtubei/v1/next?prettyPrint=false", {"context": ctx, "continuation": t[0]})
            rows = comments(c, [])
            print("  comments", len(rows)); print(*rows[:8], sep="\n   ")
    except Exception as e:
        print(vid, "failed", type(e).__name__, str(e)[:300])
