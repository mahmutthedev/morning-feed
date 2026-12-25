"""Throwaway: what loads from GitHub's servers. Never merged."""
import sys, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, ".")
from morning_feed import youtube as y, feeds as f, talks as t
from morning_feed.dates import utc_now
now = utc_now()
H = "mattpocockuk ColeMedin indydevdan samwitteveenai AIJasonZ TinaHuang1 GregIsenberg rileybrownai LiamOttley mreflow AIDailyBrief NateBJones mickmumpitz TheoreticallyMedia curiousrefuge briancasel t3dotgg matthew_berman Itssssss_Jack Chase-H-AI OpenAIDevs Remotion runwayml HeyGen_Official Fireship".split()
print("== channels")
for h in H:
    try:
        p = y.parse_channel_page(y.fetch_page("https://www.youtube.com/@%s/videos" % h), now)
        print("OK", h, "|", p["name"], "|", p["subscribers"], "|", [(str(v.get("published"))[:10], v.get("views"), v["title"][:60]) for v in p["videos"][:3]])
    except Exception as e: print("NO", h, str(e)[:100])
    time.sleep(0.7)
print("== topic search, this week")
for q in ["Claude Code", "Codex OpenAI", "AI agents", "AI video editing", "AI video generation", "Blender AI", "Claude Design", "GitHub AI projects", "AI automation business", "new AI model"]:
    try:
        rows = t.parse_search(y.fetch_page("https://www.youtube.com/results?search_query=%s&sp=%s" % (urllib.parse.quote_plus(q), t.THIS_WEEK)), now)
        print("--", q, len(rows))
        for r in sorted(rows, key=lambda r: -r["views"])[:9]: print("    ", r["views"], r["length"], "V" if r["verified"] else "-", str(r["published"])[:10], r["handle"], "|", r["title"][:90])
    except Exception as e: print("NO", q, str(e)[:100])
    time.sleep(1)
print("== feeds")
F = """https://blog.fsck.com/feed/atom.xml https://blog.fsck.com/feed.xml https://www.aihero.dev/rss.xml https://mitchellh.com/feed.xml https://lucumr.pocoo.org/feed.atom https://lucumr.pocoo.org/feed.xml https://mariozechner.at/rss.xml https://hamel.dev/index.xml https://magazine.sebastianraschka.com/feed https://sebastianraschka.com/rss_feed.xml https://www.lennysnewsletter.com/feed https://addyo.substack.com/feed https://addyosmani.com/rss.xml https://news.smol.ai/rss.xml https://www.agenticcodingweekly.com/feed https://newsletter.semianalysis.com/feed https://metr.org/feed.xml https://blog.modelcontextprotocol.io/index.xml https://www.remotion.dev/blog/rss.xml https://bun.sh/rss.xml https://bun.com/rss.xml https://github.blog/ai-and-ml/feed/ https://vercel.com/atom https://aicinema.substack.com/feed https://www.platformer.news/rss/ https://www.platformer.news/feed https://mshibanami.github.io/GitHubTrendingRSS/daily/all.xml https://mshibanami.github.io/GitHubTrendingRSS/weekly/all.xml https://github.com/HuggerHustle/ai-radar/issues.atom https://steipete.me/rss.xml https://www.latent.space/feed https://openrouter.ai/blog/rss.xml https://nousresearch.com/feed https://www.creativeainews.com/feed https://www.creativeainews.com/rss.xml https://www.bensbites.com/feed https://runwayml.com/news/rss.xml https://geoffreylitt.com/feed.xml https://www.normaltech.ai/feed https://epochai.substack.com/feed https://www.transformernews.ai/feed https://huggingface.co/papers.rss https://blog.replit.com/feed.xml https://cognition.ai/rss.xml https://every.to/feeds/all.xml""".split()
def one(u):
    try:
        items = f.parse_feed(f.fetch_url(u, timeout=15), {"name": u, "url": u, "section": "articles"}, now)
        return "OK %s %d | %s" % (u, len(items), [(str(i["published"])[:10], i["title"][:60]) for i in items[:3]])
    except Exception as e: return "NO %s %s" % (u, str(e)[:90])
with ThreadPoolExecutor(8) as pool: print("\n".join(pool.map(one, F)))
