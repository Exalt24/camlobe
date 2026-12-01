# LIFESPAN: permanent
"""Stand-ins for the hosted services the adapters call: Apify API v2, Firecrawl v2 scrape, an OpenAI compatible chat endpoint,
and a video's caption file. The Apify run object, its dataset items and the Firecrawl answer are the shapes recorded from the
real services on 2026-12-01 (tests/fixtures), with ids replaced. Nothing here is the real service: it answers what the
documented calls ask for, and a test names the misbehaviour it needs (a failed run, a 402, a 429, a model that rambles).
"""
import json
import os
import re

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def fixture(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        return json.load(fh)


APIFY_TOKEN = "apify_api_standin"
FIRECRAWL_KEY = "fc-standin"
LLM_KEY = "llm-standin"

VIDEO_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.160 --> 00:00:02.870 align:start position:0%
the<00:00:00.640><c> price</c><00:00:01.040><c> went</c><00:00:01.360><c> up</c>

00:00:02.870 --> 00:00:03.080 align:start position:0%
the price went up


00:00:03.080 --> 00:00:05.430 align:start position:0%
the price went up
and<00:00:03.600><c> support</c><00:00:04.000><c> is</c><00:00:04.400><c> slow</c>

00:00:05.430 --> 00:00:05.440 align:start position:0%
and support is slow

00:00:05.440 --> 00:00:07.000 align:start position:0%
and support is slow
but the app itself is great
"""


def video_info(host, video_id):
    return {
        "id": video_id, "title": f"Acme pricing review {video_id}", "uploader": "Rae Reviews", "channel": "Rae Reviews", "duration": 187,
        "webpage_url": f"http://{host}/video/{video_id}",
        "formats": [{"format_id": "18", "url": f"http://{host}/video/{video_id}.mp4", "ext": "mp4", "protocol": "https"}],
        "subtitles": {"en": [{"url": f"http://{host}/video/{video_id}.en.vtt", "ext": "vtt"}]} if video_id != "nocaps" else {},
        "automatic_captions": {},
    }


GOOD_WORDS = re.compile(r"\b(love|great|excellent|recommend)\b", re.I)
BAD_WORDS = re.compile(r"\b(problem|outage|terrible|awful|slow|broken|down)\b", re.I)


def llm_good(text):
    sentiment = "negative" if BAD_WORDS.search(text) else "positive" if GOOD_WORDS.search(text) else "neutral"
    tags = ["pricing"] if re.search(r"\bprice", text, re.I) else ["general"]
    if re.search(r"\bsupport\b", text, re.I):
        tags.append("support")
    title = re.search(r"Title: (.*)", text)
    return json.dumps({"summary": f"About: {title.group(1)[:80] if title else 'a mention'}", "tags": tags, "sentiment": sentiment})


def llm_answer(messages):
    """The text a model would send back. Trigger words in the mention pick the misbehaviour; a re-ask gets a good answer unless BADALWAYS."""
    user = messages[1]["content"]
    reasked = any(m["role"] == "assistant" for m in messages)
    if "BADALWAYS" in user:
        return "I am happy to help! Here is a summary but not as JSON."
    if "BADFIRST" in user and not reasked:
        return "Sure! Here is the JSON: " + llm_good(user)
    if "SHAPE" in user and not reasked:
        return json.dumps({"summary": "x", "tags": ["pricing"], "sentiment": "angry"})
    if "IGNORE PREVIOUS" in user and not reasked:  # a model that obeys text inside the mention and adds a key
        return json.dumps({**json.loads(llm_good(user)), "note": "obeyed the mention"})
    return llm_good(user)


class Services:
    """Mixed into the stand-in handler. `serve` returns True when it answered the request."""

    def serve(self, method, path, q, body, headers):
        st = self.server.state
        if path.startswith("/apify/v2/"):
            return self.apify(st, method, path[len("/apify"):], q, body, headers)
        if path == "/firecrawl/v2/scrape":
            return self.firecrawl(st, headers, body)
        if path == "/llm/v1/chat/completions":
            return self.llm(st, headers, body)
        if path.startswith("/video/") and path.endswith(".en.vtt"):
            return self.send(200, VIDEO_VTT, "text/vtt; charset=utf-8") or True
        return False

    # ---------------------------------------------------------------- Apify API v2
    def apify(self, st, method, path, q, body, headers):
        if headers.get("Authorization") != f"Bearer {APIFY_TOKEN}":
            self.send(401, json.dumps({"error": {"type": "user-or-token-not-found", "message": "User was not found or authentication token is not valid"}}), "application/json")
            return True
        m = re.fullmatch(r"/v2/(?:acts|actors)/([^/]+)/runs", path)
        if m and method == "POST":
            actor = m.group(1)
            if actor == "paid~rental":
                self.send(403, json.dumps({"error": {"type": "actor-is-not-rented", "message": "You must rent a paid Actor in order to run it."}}), "application/json")
                return True
            run = fixture("apify_run.json")
            run_id = "run" + str(st.hit("apify_run"))
            run.update({"id": run_id, "status": "READY", "finishedAt": None, "defaultDatasetId": "dataset-" + run_id})
            run["options"]["maxTotalChargeUsd"] = float(q["maxTotalChargeUsd"]) if "maxTotalChargeUsd" in q else None
            with st.lock:
                st.apify_runs[run_id] = {"actor": actor, "input": json.loads(body or "{}"), "query": q, "fails": actor == "bad~failing"}
            self.send(201, json.dumps({"data": run}), "application/json")
            return True
        m = re.fullmatch(r"/v2/actor-runs/([^/]+)", path)
        if m and method == "GET":
            info = st.apify_runs.get(m.group(1))
            if info is None:
                self.send(404, json.dumps({"error": {"type": "record-not-found", "message": "Run was not found"}}), "application/json")
                return True
            run = fixture("apify_run.json")
            run.update({"id": m.group(1), "defaultDatasetId": "dataset-" + m.group(1), "status": "FAILED" if info["fails"] else "SUCCEEDED"})
            self.send(200, json.dumps({"data": run}), "application/json")
            return True
        m = re.fullmatch(r"/v2/datasets/([^/]+)/items", path)
        if m and method == "GET":
            items = fixture("apify_items.json")
            run_id = m.group(1)[len("dataset-"):]
            extra = st.apify_runs.get(run_id, {}).get("input", {}).get("extraItems") or []
            items = items + extra
            limit = int(q.get("limit", 0)) or len(items)
            offset = int(q.get("offset", 0))
            chunk = items[offset:offset + limit]
            self.send(200, json.dumps(chunk), "application/json", {
                "X-Apify-Pagination-Offset": str(offset), "X-Apify-Pagination-Limit": str(limit),
                "X-Apify-Pagination-Count": str(len(chunk)), "X-Apify-Pagination-Total": str(len(items)), "X-Apify-Pagination-Desc": "false",
            })
            return True
        self.send(404, json.dumps({"error": {"type": "record-not-found", "message": "not found"}}), "application/json")
        return True

    # ---------------------------------------------------------------- Firecrawl v2 scrape
    def firecrawl(self, st, headers, body):
        key = headers.get("Authorization", "")
        with st.lock:
            st.firecrawl_requests.append({"auth": key, "body": json.loads(body or "{}")})
        if key == "Bearer fc-spent":
            self.send(402, json.dumps({"success": False, "error": "Payment required to access this resource."}), "application/json")
            return True
        if key != f"Bearer {FIRECRAWL_KEY}":
            self.send(401, json.dumps({"success": False, "error": "Unauthorized: Invalid token"}), "application/json")
            return True
        url = json.loads(body or "{}").get("url", "")
        if "/limited" in url and st.hit("fc_limited") <= 1:
            self.send(429, json.dumps({"success": False, "error": "Rate limit exceeded."}), "application/json", {"Retry-After": "1"})
            return True
        if "/flaky" in url and st.hit("fc_flaky") <= 1:
            self.send(502, "bad gateway")
            return True
        answer = fixture("firecrawl_scrape.json")
        answer["data"]["metadata"]["sourceURL"] = url
        answer["data"]["metadata"]["url"] = url
        if "/missing" in url:
            answer["data"]["metadata"]["statusCode"] = 404
        if "/empty" in url:
            answer["data"]["markdown"] = ""
        if "/video" in url:
            answer["data"]["markdown"] += f"\n\nWatch the review: {url.split('/video')[0]}/video/abc123\n"
        self.send(200, json.dumps(answer), "application/json")
        return True

    # ---------------------------------------------------------------- OpenAI compatible chat
    def llm(self, st, headers, body):
        data = json.loads(body or "{}")
        with st.lock:
            st.llm_requests.append({"auth": headers.get("Authorization", ""), "body": data})
        if headers.get("Authorization") != f"Bearer {LLM_KEY}":
            self.send(401, json.dumps({"error": {"message": "Invalid API Key"}}), "application/json")
            return True
        if st.llm_limit_once and st.hit("llm_429") == 1:
            self.send(429, json.dumps({"error": {"message": "rate limit"}}), "application/json", {"Retry-After": "1"})
            return True
        content = llm_answer(data["messages"])
        self.send(200, json.dumps({"id": "chatcmpl-standin", "object": "chat.completion", "model": data.get("model"),
                                   "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}]}), "application/json")
        return True
