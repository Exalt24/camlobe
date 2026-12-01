# LIFESPAN: permanent
"""A local stand-in for the public sources, written from the shape of the real pages and feeds.

Run by hand with `python -m tests.standin --port 8765`, or started inside a test. It keeps a log of every request
(time, method, path, user agent) so a test can say what the crawler asked for and when.
It is not any real site: markup and headers follow phpBB-style topic lists, schema.org review microdata,
RSS 2.0 with RFC 5005 paging, Atom, and the documented shape of Reddit's OAuth listing.
"""
import argparse
import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .standin_services import Services

ROBOTS = "User-agent: *\nDisallow: /private/\nDisallow: /forum/t/9\n"


def rss(items, next_url=None, title="Stand-in news"):
    nxt = f'<atom:link rel="next" href="{next_url}"/>' if next_url else ""
    body = "".join(
        f"<item><title>{i['title']}</title><link>{i['link']}</link><guid isPermaLink=\"false\">{i['guid']}</guid>"
        f"<pubDate>{i['date']}</pubDate><dc:creator>{i['author']}</dc:creator>"
        f"<description><![CDATA[{i['body']}]]></description></item>"
        for i in items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<channel><title>{title}</title><link>http://stand-in.invalid/</link>{nxt}{body}</channel></rss>"
    )


NEWS_PAGE_1 = [
    {"title": "Acme raises prices again", "link": "/news/acme-prices?utm_source=feed", "guid": "n1", "date": "Fri, 27 Nov 2026 08:00:00 GMT",
     "author": "Rae", "body": "<p>Acme says its <b>subscription</b> price goes up 12% in January.</p>"},
    {"title": "Outage hits Acme checkout", "link": "/news/acme-outage", "guid": "n2", "date": "Sat, 28 Nov 2026 10:30:00 +0000",
     "author": "Sam", "body": "<p>The checkout was down for two hours and customers say support was slow to answer.</p>"},
    {"title": "Reviewers love the new Acme app", "link": "/news/acme-app", "guid": "n3", "date": "Sun, 29 Nov 2026 07:45:00 GMT",
     "author": "Rae", "body": "<p>Early reviews call the redesign excellent and easy to recommend to new users.</p>"},
]
NEWS_PAGE_2 = [
    # the same article as n1 under a tracking-parameter address: it must be stored once
    {"title": "Acme raises prices again", "link": "/news/acme-prices?utm_campaign=x#top", "guid": "n1b", "date": "Fri, 27 Nov 2026 08:00:00 GMT",
     "author": "Rae", "body": "<p>Acme says its <b>subscription</b> price goes up 12% in January.</p>"},
    {"title": "Competitor lures Acme customers", "link": "/news/rival-switch", "guid": "n4", "date": "Mon, 30 Nov 2026 12:00:00 GMT",
     "author": "Lee", "body": "<p>Several customers say they switched to an alternative after the price change.</p>"},
]

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Stand-in atom</title>
  <link rel="self" href="/news/atom.xml"/>
  <entry><title>Atom entry one</title><link rel="alternate" href="/atom/one"/><id>urn:a1</id>
    <updated>2026-11-29T10:00:00Z</updated><author><name>Kit</name></author>
    <summary type="html">&lt;p&gt;The cost of the plan is a problem for small teams and they say so.&lt;/p&gt;</summary></entry>
  <entry><title>Atom entry two</title><link rel="alternate" href="/atom/two"/><id>urn:a2</id>
    <published>2026-11-30T09:00:00+08:00</published><author><name>Kit</name></author>
    <content type="html">&lt;p&gt;A short note.&lt;/p&gt;</content></entry>
</feed>"""

FORUM_ROWS = {
    1: [(101, "Is the price worth it?", "alice", "2026-11-28T09:15:00+00:00", 12),
        (102, "Checkout keeps timing out", "bob", "2026-11-28T11:00:00+00:00", 4),
        (9, "Private staff thread", "mod", "2026-11-28T11:30:00+00:00", 1)],
    2: [(103, "Switching to an alternative", "carol", "2026-11-29T08:00:00+00:00", 7),
        (104, "Support answered in ten minutes, great", "dave", "2026-11-29T09:00:00+00:00", 2),
        (102, "Checkout keeps timing out", "bob", "2026-11-28T11:00:00+00:00", 4)],  # shown on two pages while topics move
    3: [(105, "Which plan do you use?", "erin", "2026-11-30T07:30:00+00:00", 3)],
}


def forum_page(page, layout="classic"):
    rows = FORUM_ROWS.get(page, [])
    if layout == "classic":
        items = "".join(
            f'<li class="row"><a class="topictitle" href="/forum/t/{tid}">{title}</a>'
            f'<span class="by">by <a class="username">{who}</a> <time datetime="{when}">{when[:10]}</time></span>'
            f'<span class="replies">{n}</span><div class="snippet">{title}: opening lines of the topic.</div></li>'
            for tid, title, who, when, n in rows
        )
        nxt = f'<a rel="next" href="/forum/?page={page + 1}">Next</a>' if page < 3 else ""
        return f'<html><body><h1>General</h1><ul class="topiclist">{items}</ul>{nxt}</body></html>'
    if layout == "cards":
        items = "".join(
            f'<div class="topic-card"><h3><a href="/forum/t/{tid}">{title}</a></h3><span class="author">{who}</span>'
            f'<time datetime="{when}">{when[:10]}</time><p class="excerpt">{title}: opening lines of the topic.</p></div>'
            for tid, title, who, when, n in rows
        )
        nxt = f'<a class="next-page" href="/forum/?layout=cards&page={page + 1}">Next</a>' if page < 3 else ""
        return f"<html><body><div class='topics'>{items}</div>{nxt}</body></html>"
    return "<html><body><div class='redesigned-app-root' data-v='9'></div><script>boot()</script></body></html>"


def thread_page(tid):
    return (f'<html><body><div class="postbody"><p>Full first post of topic {tid}. The price and the support '
            f"are discussed in detail here, and someone says the checkout is broken again.</p></div>"
            f'<div class="postbody"><p>A reply that must not be the stored body.</p></div></body></html>')


REVIEWS = {
    1: [("Great value", "Mia", "2026-11-25", 5, "I love it, would recommend to anyone who needs this tool every day.", "/reviews/r/1"),
        ("Terrible support", "Joe", "2026-11-26", 1, "Awful customer service, my ticket waited for a week and nobody answered.", "/reviews/r/2")],
    2: [("Fine", "Ana", "2026-11-27", 3, "Works as described, nothing more to say about it this time.", "/reviews/r/3"),
        ("Great value", "Mia", "2026-11-25", 5, "I love it, would recommend to anyone who needs this tool every day.", "/reviews/r/1b")],
}


def reviews_page(page, variant="v1"):
    rows = REVIEWS.get(page, [])
    if variant == "v1":
        items = "".join(
            f'<div itemprop="review" itemscope itemtype="https://schema.org/Review"><h3 itemprop="name">{t}</h3>'
            f'<span itemprop="author">{a}</span><meta itemprop="datePublished" content="{d}">'
            f'<div itemprop="reviewRating" itemscope><meta itemprop="ratingValue" content="{r}"></div>'
            f'<p itemprop="reviewBody">{b}</p><a class="permalink" href="{p}">link</a></div>'
            for t, a, d, r, b, p in rows
        )
        nxt = f'<a rel="next" href="/reviews/?page={page + 1}">Next</a>' if page < 2 else ""
        return f'<html><body><h1 itemprop="name">Acme</h1>{items}{nxt}</body></html>'
    if variant == "v2":
        items = "".join(
            f'<article class="review-card"><h4 class="title">{t}</h4><span class="who">{a}</span><time datetime="{d}"></time>'
            f'<div class="stars" data-rating="{r}"></div><p class="text">{b}</p><a class="permalink" href="{p}">link</a></article>'
            for t, a, d, r, b, p in rows
        )
        nxt = f'<a class="next-page" href="/reviews/?variant=v2&page={page + 1}">Next</a>' if page < 2 else ""
        return f"<html><body>{items}{nxt}</body></html>"
    return "<html><body><main id='app'></main><script src='/bundle.js'></script></body></html>"


REDDIT_POSTS = [
    {"name": f"t3_a{i}", "title": f"Post {i} about Acme pricing", "selftext": f"Body of post {i}: the price is a problem for me.",
     "author": f"user{i}", "created_utc": 1796000000 + i * 60, "permalink": f"/r/acme/comments/a{i}/post_{i}/"}
    for i in range(1, 6)
]


class State:
    def __init__(self):
        self.log = []
        self.counts = {}
        self.lock = threading.Lock()
        self.token_requests = []
        self.broken_topics = set()
        self.apify_runs = {}
        self.firecrawl_requests = []
        self.llm_requests = []
        self.llm_limit_once = False

    def hit(self, key):
        with self.lock:
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]


class Handler(Services, BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, status, body, ctype="text/html; charset=utf-8", headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self.route("POST")

    def do_GET(self):
        self.route("GET")

    def route(self, method):
        st = self.server.state
        parts = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        path = parts.path
        length = int(self.headers.get("Content-Length") or 0)
        form = self.rfile.read(length).decode() if length else ""
        with st.lock:
            st.log.append({"t": time.monotonic(), "method": method, "path": self.path, "ua": self.headers.get("User-Agent", "")})
        base = f"http://{self.headers.get('Host')}"
        if path == "/robots.txt":
            return self.send(200, ROBOTS, "text/plain")
        if path == "/news/feed.xml":
            page = int(q.get("page", 1))
            if page == 1:
                return self.send(200, rss(NEWS_PAGE_1, f"{base}/news/feed.xml?page=2"), "application/rss+xml")
            return self.send(200, rss(NEWS_PAGE_2), "application/rss+xml")
        if path == "/news/atom.xml":
            return self.send(200, ATOM, "application/atom+xml")
        if path == "/flaky/feed.xml":  # 503 twice, then fine
            if st.hit("flaky") <= 2:
                return self.send(503, "unavailable")
            return self.send(200, rss(NEWS_PAGE_1[:1]), "application/rss+xml")
        if path == "/limited/feed.xml":  # 429 with Retry-After once
            if st.hit("limited") == 1:
                return self.send(429, "slow down", headers={"Retry-After": "2"})
            return self.send(200, rss(NEWS_PAGE_1[:1]), "application/rss+xml")
        if path == "/blocked/feed.xml":
            return self.send(403, "<html>Access denied. Please complete the challenge.</html>")
        if path == "/empty/feed.xml":
            return self.send(200, rss([]), "application/rss+xml")
        if path == "/notafeed/feed.xml":
            return self.send(200, "<html><body>We moved. <a href='/new'>Here</a></body></html>")
        if path == "/forum/":
            if q.get("layout") == "cards":
                return self.send(200, forum_page(int(q.get("page", 1)), "cards"))
            if q.get("layout") == "redesign":
                return self.send(200, forum_page(1, "redesign"))
            return self.send(200, forum_page(int(q.get("page", 1))))
        if path.startswith("/forum/t/"):
            tid = path.rsplit("/", 1)[1]
            if tid in st.broken_topics:
                return self.send(500, "boom")
            return self.send(200, thread_page(tid))
        if path == "/reviews/":
            return self.send(200, reviews_page(int(q.get("page", 1)), q.get("variant", "v1")))
        if path == "/api/v1/access_token":
            auth = self.headers.get("Authorization", "")
            with st.lock:
                st.token_requests.append({"auth": auth, "ua": self.headers.get("User-Agent", ""), "form": form})
            expected = "Basic " + base64.b64encode(b"cid:csecret").decode()
            if method != "POST" or auth != expected or "grant_type=client_credentials" not in form:
                return self.send(401, json.dumps({"error": 401}), "application/json")
            return self.send(200, json.dumps({"access_token": "tok-123", "token_type": "bearer", "expires_in": 3600}), "application/json")
        if path.startswith("/r/") and path.endswith("/new"):
            if self.headers.get("Authorization") != "bearer tok-123" or "(by /u/" not in self.headers.get("User-Agent", ""):
                return self.send(401, json.dumps({"error": 401}), "application/json")
            after = q.get("after")
            start = 0 if not after else next(i for i, p in enumerate(REDDIT_POSTS) if p["name"] == after) + 1
            chunk = REDDIT_POSTS[start:start + 2]
            nxt = chunk[-1]["name"] if start + 2 < len(REDDIT_POSTS) else None
            body = {"kind": "Listing", "data": {"after": nxt, "children": [{"kind": "t3", "data": p} for p in chunk]}}
            return self.send(200, json.dumps(body), "application/json", {"X-Ratelimit-Remaining": "98", "X-Ratelimit-Reset": "300"})
        if self.serve(method, path, q, form, self.headers):
            return None
        return self.send(404, "not found")


class StandIn:
    def __init__(self, port=0):
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.state = State()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    @property
    def state(self):
        return self.server.state

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def paths(self):
        return [r["path"] for r in self.state.log]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    srv = StandIn(args.port)
    print(f"stand-in on {srv.base}", flush=True)
    srv.server.serve_forever()
