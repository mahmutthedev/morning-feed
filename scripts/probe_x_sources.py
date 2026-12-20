"""Probe keyless (non-Apify) ways to read the X accounts' recent posts.

Run on a GitHub runner: python3 scripts/probe_x_sources.py accounts.txt out.json
Prints one line per source and account; writes the full numbers to out.json.
Standard library only. Nothing secret is used or printed.
"""
import json, re, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
NOW = datetime.now(timezone.utc)
SINCE = NOW - timedelta(hours=48)


def get(url, headers=None, data=None, timeout=25):
    h = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h, data=data, method="POST" if data is not None else "GET")
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace"), time.time() - t
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300], time.time() - t
    except Exception as e:  # noqa
        return 0, repr(e)[:300], time.time() - t


def syndication(handle):
    code, body, secs = get("https://syndication.twitter.com/srv/timeline-profile/screen-name/" + handle)
    out = {"status": code, "secs": round(secs, 2)}
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', body, re.S)
    if not m:
        out["note"] = body[:160]
        return out
    data = json.loads(m.group(1))
    entries = (((data.get("props") or {}).get("pageProps") or {}).get("timeline") or {}).get("entries") or []
    tweets = [e.get("content", {}).get("tweet") for e in entries if e.get("type") == "tweet"]
    tweets = [t for t in tweets if t]
    dates = []
    own = 0
    for t in tweets:
        try:
            dates.append(datetime.strptime(t["created_at"], "%a %b %d %H:%M:%S %z %Y"))
        except Exception:
            pass
        if (t.get("user") or {}).get("screen_name", "").lower() == handle.lower() and not t.get("retweeted_status") and not t.get("in_reply_to_status_id_str"):
            own += 1
    out.update(tweets=len(tweets), own=own, newest=max(dates).isoformat() if dates else None,
               oldest=min(dates).isoformat() if dates else None,
               last48h=sum(1 for d in dates if d >= SINCE))
    if tweets:
        out["sample_keys"] = sorted(tweets[0].keys())[:40]
    return out


def nitter(host, handle):
    code, body, secs = get("https://%s/%s/rss" % (host, handle), headers={"Accept": "application/rss+xml,text/xml"})
    out = {"status": code, "secs": round(secs, 2)}
    items = re.findall(r"<item>(.*?)</item>", body, re.S)
    if code != 200 or not items:
        out["note"] = re.sub(r"\s+", " ", body[:160])
        return out
    dates = []
    for it in items:
        m = re.search(r"<pubDate>(.*?)</pubDate>", it)
        if m:
            try:
                dates.append(parsedate_to_datetime(m.group(1)))
            except Exception:
                pass
    out.update(tweets=len(items), newest=max(dates).isoformat() if dates else None,
               last48h=sum(1 for d in dates if d >= SINCE))
    return out


BEARER = "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"


def guest_graphql(handles):
    code, body, secs = get("https://api.x.com/1.1/guest/activate.json", headers={"Authorization": "Bearer " + BEARER}, data=b"")
    out = {"activate_status": code, "secs": round(secs, 2)}
    try:
        gt = json.loads(body)["guest_token"]
    except Exception:
        out["note"] = body[:160]
        return out
    out["got_guest_token"] = True
    h = {"Authorization": "Bearer " + BEARER, "x-guest-token": gt, "Content-Type": "application/json"}
    feats = json.dumps({"hidden_profile_subscriptions_enabled": True, "responsive_web_graphql_exclude_directive_enabled": True,
                        "verified_phone_label_enabled": False, "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
                        "responsive_web_graphql_timeline_navigation_enabled": True, "creator_subscriptions_tweet_preview_api_enabled": True,
                        "highlights_tweets_tab_ui_enabled": True, "subscriptions_verification_info_is_identity_verified_enabled": True,
                        "subscriptions_verification_info_verified_since_enabled": True, "rweb_tipjar_consumption_enabled": True})
    from urllib.parse import quote
    url = "https://api.x.com/graphql/xmU6X_CKVnQ5lSrCbAmJsg/UserByScreenName?variables=%s&features=%s" % (
        quote(json.dumps({"screen_name": handles[0]})), quote(feats))
    code, body, _ = get(url, headers=h)
    out["user_lookup_status"] = code
    out["user_lookup_note"] = body[:200]
    return out


def main():
    handles = [l.strip() for l in open(sys.argv[1]) if l.strip() and not l.startswith("#")]
    report = {"when": NOW.isoformat(), "accounts": len(handles), "sources": {}}

    def run(name, fn):
        t = time.time()
        per = {}
        for h in handles:
            per[h] = fn(h)
            r = per[h]
            print("%-28s %-16s %s %s posts=%s 48h=%s newest=%s %s" % (name, h, r.get("status"), r.get("secs"), r.get("tweets"),
                  r.get("last48h"), r.get("newest"), (r.get("note") or "")[:80].replace("\n", " ")), flush=True)
            time.sleep(1)
        ok = [h for h, r in per.items() if r.get("tweets")]
        report["sources"][name] = {"accounts_ok": len(ok), "posts": sum(r.get("tweets") or 0 for r in per.values()),
                                   "posts_48h": sum(r.get("last48h") or 0 for r in per.values()),
                                   "seconds": round(time.time() - t, 1), "per_account": per}
        print("== %s: %d/%d accounts, %d posts (%d in 48 h), %.0f s" % (name, len(ok), len(handles),
              report["sources"][name]["posts"], report["sources"][name]["posts_48h"], time.time() - t), flush=True)

    run("syndication", syndication)
    for host in ["nitter.net", "xcancel.com", "nitter.poast.org", "nitter.privacyredirect.com", "nitter.tiekoetter.com",
                 "lightbrd.com", "nitter.space", "nuku.trabun.org", "nitter.kuuro.net"]:
        # probe each host on 3 accounts first; full run only if it answers
        sub = {h: nitter(host, h) for h in handles[:3]}
        good = any(r.get("tweets") for r in sub.values())
        print("-- %s quick check: %s" % (host, {h: (r.get("status"), r.get("tweets"), (r.get("note") or "")[:60]) for h, r in sub.items()}), flush=True)
        if good:
            run("nitter:" + host, lambda h, host=host: nitter(host, h))
        else:
            report["sources"]["nitter:" + host] = {"accounts_ok": 0, "quick_check": sub}
    report["sources"]["guest_graphql"] = guest_graphql(handles)
    print("guest_graphql", json.dumps(report["sources"]["guest_graphql"])[:400])
    json.dump(report, open(sys.argv[2], "w"), indent=1)


main()
