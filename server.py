#!/usr/bin/env python3
"""Local web UI for yqk (一起看).

Run:
    python3 server.py
    # open http://127.0.0.1:8090

The backend uses the bundled yqk.py (config discovery + signed API calls) and
proxies HLS manifests/segments so the browser can play without CORS or
certificate problems.  It is a personal LAN client: bind 127.0.0.1 by default.
"""
import argparse
import concurrent.futures
import contextlib
import io
import json
import mimetypes
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import yqk  # noqa: E402
except ModuleNotFoundError:
    # Compatibility with the original workspace layout (web/ next to work/).
    sys.path.insert(0, os.path.join(HERE, "..", "work"))
    import yqk  # noqa: E402

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
API_LOCK = threading.Lock()  # serializes upstream client refresh (re-discover)
CLIENT = None
CLIENT_EPOCH = 0
HOME_LOCK = threading.Lock()
HOME_CACHE = {"t": 0.0, "data": None}
CATEGORY_LOCK = threading.Lock()
CATEGORY_CACHE = {}  # channelId -> (time, data)
IMAGE_MAX = 12 * 1024 * 1024
IMG_LOCK = threading.Lock()
FAILED_HOSTS = {}  # host -> time of last failure; fail fast for 10 minutes
# Only the frontend is public. Never serve yqk.py/server.py (credentials/paths).
STATIC_FILES = {"index.html", "app.js", "style.css", "hls.min.js"}

PLACEHOLDER_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450">'
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#232533"/><stop offset="1" stop-color="#121319"/>'
    '</linearGradient></defs><rect width="300" height="450" fill="url(#g)"/>'
    '<circle cx="150" cy="200" r="34" fill="none" stroke="#3a3d4d" stroke-width="6"/>'
    '<path d="M140 186 L166 200 L140 214 Z" fill="#3a3d4d"/>'
    "</svg>"
).encode("utf-8")


# --------------------------------------------------------------------------- #
# yqk API helpers
# --------------------------------------------------------------------------- #
PROBE_TIMEOUT = 10  # per-candidate timeout while (re)discovering a live base
API_TIMEOUT = 45    # normal upstream request timeout (slow upstream calls hit ~27s)


def _new_client(skip_base=None):
    """Discover candidate API domains and probe them in parallel.

    Returns a ready YQK client bound to the first candidate (in config order,
    the known-bad base last) whose basic/init answers, or None. Probing runs
    concurrently so a dead domain costs at most PROBE_TIMEOUT, not N*timeout.
    """
    probe = yqk.YQK(timeout=PROBE_TIMEOUT)
    with contextlib.redirect_stdout(io.StringIO()):
        probe.discover()
    cands = list(probe.candidates or [])
    if skip_base:
        bad = skip_base.rstrip("/")
        cands = ([d for d in cands if d.rstrip("/") != bad]
                 + [d for d in cands if d.rstrip("/") == bad])
    if not cands:
        return None
    cfg = getattr(probe, "cfg", None)
    found = {}
    found_lock = threading.Lock()

    def probe_one(dom):
        c = yqk.YQK(timeout=PROBE_TIMEOUT)
        c.cfg = cfg
        c.candidates = [dom]
        # NB: no contextlib.redirect_stdout here - it swaps sys.stdout globally
        # and is not thread-safe; yqk's one-line init print is harmless noise.
        try:
            c.init()  # targets = [dom] only
        except Exception:
            return
        if c.base:
            with found_lock:
                found.setdefault(dom, c)

    for d in cands:
        threading.Thread(target=probe_one, args=(d,), daemon=True).start()
    deadline = time.time() + PROBE_TIMEOUT + 4
    while time.time() < deadline:
        with found_lock:
            if found:
                break
        time.sleep(0.1)
    winner = next((found[d] for d in cands if d in found), None)
    if winner is None:
        return None
    winner.http.timeout = API_TIMEOUT
    winner.candidates = list(probe.candidates or [])
    return winner


def init_client():
    global CLIENT, CLIENT_EPOCH
    c = _new_client()
    if c is None:
        raise SystemExit("no live API domain")
    CLIENT = c
    CLIENT_EPOCH += 1


def _call(client, path, params):
    j = client.api(path, **params)
    if isinstance(j, dict) and "_raw" in j:
        raise RuntimeError("bad upstream response: HTTP %s" % j.get("_status"))
    return j


def api(path, **params):
    """Call the upstream yqk API with one automatic failover.

    The upstream API domains rotate and die. If a call fails at the transport
    level (timeout, connection reset, non-JSON answer) the client is rebuilt
    on a fresh live domain and the call is retried once. Concurrent failures
    share one refresh (guarded by API_LOCK + CLIENT_EPOCH).
    """
    global CLIENT, CLIENT_EPOCH
    client, epoch = CLIENT, CLIENT_EPOCH
    try:
        return _call(client, path, params)
    except Exception as err:
        with API_LOCK:
            if CLIENT_EPOCH == epoch:  # nobody refreshed while we waited
                bad = client.base if client else None
                fresh = _new_client(skip_base=bad)
                if fresh is not None:
                    CLIENT = fresh
                    CLIENT_EPOCH += 1
                    print("[!] upstream api failed (%s: %s); switched base %s -> %s"
                          % (type(err).__name__, err, bad, fresh.base), flush=True)
            client = CLIENT
        try:
            return _call(client, path, params)
        except Exception:
            raise err


def norm_vod(v):
    if not isinstance(v, dict):
        return None
    vid = v.get("vodId")
    if vid is None:
        return None
    return {
        "id": vid,
        "name": v.get("vodName") or v.get("name") or "",
        "cover": v.get("coverImg") or v.get("cover") or "",
        "score": v.get("score") or "",
        "remark": v.get("remark") or "",
        "flags": v.get("flags") or "",
        "watching": v.get("watchingCountDesc") or "",
        "intro": v.get("intro") or "",
    }


def home_data():
    now = time.time()
    with HOME_LOCK:
        cached = HOME_CACHE["data"]
        if cached is not None and now - HOME_CACHE["t"] < 120:
            return cached
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=3)
    try:
        f_header = ex.submit(api, "/v2/api/home/header")
        f_first = ex.submit(api, "/v2/api/home/firstScreen")
        f_body = ex.submit(api, "/v2/api/home/body")
        j = f_header.result()
        if not j.get("result"):
            return {"error": j.get("msg") or "home api failed"}
        header = j.get("data") or {}
        j = f_first.result()
        if not j.get("result"):
            return {"error": j.get("msg") or "home api failed"}
        first = j.get("data") or {}
        jb = f_body.result()
        body = (jb.get("data") or {}) if jb.get("result") else {}
    finally:
        ex.shutdown(wait=False)

    hot = [x for x in (norm_vod(v) for v in (first.get("hotVodList") or [])) if x]
    topics = []
    for t in body.get("vodTopicList") or []:
        vods = [x for x in (norm_vod(v) for v in (t.get("vodList") or [])) if x]
        if not vods:
            continue
        topics.append({
            "id": t.get("vodTopicId"),
            "name": t.get("topicName") or "推荐",
            "intro": t.get("intro") or "",
            "cover": t.get("coverImg") or "",
            "vods": vods,
        })
    channels = [{"id": c.get("channelId"), "name": c.get("channelName") or ""}
                for c in (header.get("channeList") or []) if c.get("channelName")]
    result = {
        "hot": hot,
        "topics": topics,
        "hotKeywords": header.get("hotKeywordList") or [],
        "channels": channels,
    }
    with HOME_LOCK:
        HOME_CACHE["t"] = time.time()
        HOME_CACHE["data"] = result
    return result


def category_data(channel_id):
    now = time.time()
    with CATEGORY_LOCK:
        item = CATEGORY_CACHE.get(channel_id)
        if item and now - item[0] < 120:
            return item[1]

    cj = api("/v2/api/channel/childListView", channelId=channel_id)
    if not cj.get("result"):
        return {"error": cj.get("msg") or "分类接口失败"}
    children = [
        {"id": c.get("channelId"), "name": c.get("channelName") or ""}
        for c in ((cj.get("data") or {}).get("childChannelList") or [])
        if c.get("channelName")
    ]

    topics = []
    tj = api("/v2/api/channel/topicListView", channelId=channel_id)
    if tj.get("result"):
        for t in ((tj.get("data") or {}).get("topicList") or []):
            vods = [x for x in (norm_vod(v) for v in (t.get("vodList") or [])) if x]
            if not vods:
                continue
            topics.append({
                "id": t.get("vodTopicId"),
                "name": t.get("topicName") or "推荐",
                "intro": t.get("intro") or "",
                "cover": t.get("coverImg") or "",
                "vods": vods,
            })

    result = {"channelId": channel_id, "children": children, "topics": topics}
    with CATEGORY_LOCK:
        CATEGORY_CACHE[channel_id] = (time.time(), result)
    return result


def search_data(q):
    j = api("/v1/api/search/search", keyword=q)
    if not j.get("result"):
        return {"error": j.get("msg") or "搜索失败", "items": []}
    items = (j.get("data") or {}).get("items") or []
    return {"items": [x for x in (norm_vod(v) for v in items) if x]}


DETAIL_LOCK = threading.Lock()
DETAIL_CACHE = {}  # vodId -> (time, data)
QUALITY_LOCK = threading.Lock()
QUALITY_CACHE = {}  # (vodId, epId) -> (time, qualities)
CACHE_TTL = 120


def _cache_get(lock, cache, key):
    now = time.time()
    with lock:
        item = cache.get(key)
        if item and now - item[0] < CACHE_TTL:
            return item[1]
    return None


def _cache_put(lock, cache, key, val):
    with lock:
        cache[key] = (time.time(), val)


def detail_data(vod_id):
    hit = _cache_get(DETAIL_LOCK, DETAIL_CACHE, vod_id)
    if hit is not None:
        return hit
    j = api("/v2/api/vodInfo/index", vodId=vod_id)
    if not j.get("result"):
        return {"error": j.get("msg") or "获取详情失败"}
    d = j.get("data") or {}
    players = []
    for i, p in enumerate(d.get("playerList") or [], 1):
        eps = [{"epId": e.get("epId"), "name": e.get("epName") or str(e.get("epId"))}
               for e in (p.get("epList") or [])]
        players.append({
            "index": i,
            "name": p.get("playerName") or f"源{i}",
            "kind": p.get("vodPlayerKind"),
            "remark": p.get("remark") or "",
            "episodes": eps,
            "count": len(eps),
        })
    result = {
        "id": d.get("vodId") or vod_id,
        "name": d.get("vodName") or "",
        "cover": d.get("coverImg") or "",
        "score": d.get("score") or "",
        "year": d.get("year") or "",
        "area": d.get("areaName") or "",
        "intro": d.get("intro") or "",
        "remark": d.get("updateRemark") or "",
        "flags": d.get("flags") or " / ".join(
            str(x) for x in (d.get("year"), d.get("areaName")) if x),
        "players": players,
    }
    _cache_put(DETAIL_LOCK, DETAIL_CACHE, vod_id, result)
    return result


def quality_list(vod_id, ep_id):
    if ep_id is None:
        return []
    key = (vod_id, ep_id)
    hit = _cache_get(QUALITY_LOCK, QUALITY_CACHE, key)
    if hit is not None:
        return hit
    j = api("/v2/api/vodInfo/epDetail", vodId=vod_id, vodEpId=ep_id)
    if not j.get("result"):
        return []
    out = []
    for o in (j.get("data") or []):
        out.append({
            "res": o.get("vodResolution"),
            "name": o.get("showName") or str(o.get("vodResolution")),
            "default": bool(o.get("defaultSelect")),
        })
    _cache_put(QUALITY_LOCK, QUALITY_CACHE, key, out)
    return out


def play_data(vod_id, ep_id=None, kind=None, res=None):
    d = detail_data(vod_id)
    if d.get("error"):
        return d
    players = d.get("players") or []
    if not players:
        return {"error": "该影片没有播放源"}
    p = None
    if kind is not None:
        p = next((x for x in players if str(x.get("kind")) == str(kind)), None)
    if p is None:
        p = players[0]

    q = quality_list(vod_id, ep_id)
    if res is None:
        res = next((o["res"] for o in q if o.get("default")), q[0]["res"] if q else 3)

    if ep_id is None:
        # No episode list (a movie): playerList[].checkM3u8 is the direct URL.
        j = api("/v2/api/vodInfo/index", vodId=vod_id)
        raw = j.get("data") or {}
        rp = next((x for x in (raw.get("playerList") or [])
                   if str(x.get("vodPlayerKind")) == str(p["kind"])), None)
        url = (rp or {}).get("checkM3u8")
        if not url:
            return {"error": "没有可播放地址", "qualities": q}
        ep_name = "正片"
    else:
        j = api("/v2/api/vodInfo/playUrl", vodId=vod_id, epId=ep_id,
                vodPlayerKind=p["kind"], vodResolution=res)
        if not j.get("result"):
            return {"error": j.get("msg") or "解析播放地址失败", "qualities": q}
        data = j.get("data") or {}
        url = data.get("playUrl")
        if not url:
            return {"error": "响应没有 playUrl", "qualities": q}
        ep_name = next((e["name"] for e in p["episodes"] if e.get("epId") == ep_id), str(ep_id))
    return {
        "url": url,
        "res": res,
        "kind": p["kind"],
        "player": p["name"],
        "epId": ep_id,
        "epName": ep_name,
        "qualities": q,
    }


# --------------------------------------------------------------------------- #
# HLS / image proxy
# --------------------------------------------------------------------------- #
URI_RE = re.compile(r'URI="([^"]+)"')


def proxy_url(abs_url):
    return "/api/proxy?url=" + urllib.parse.quote(abs_url, safe="")


def rewrite_manifest(text, base_url):
    out = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            if 'URI="' in s:
                s = URI_RE.sub(
                    lambda m: 'URI="%s"' % (
                        m.group(1) if m.group(1).startswith(("data:", "skd:"))
                        else proxy_url(urllib.parse.urljoin(base_url, m.group(1)))
                    ), s)
            out.append(s)
        elif s:
            if s.startswith(("data:", "skd:")):
                out.append(s)
            else:
                out.append(proxy_url(urllib.parse.urljoin(base_url, s)))
        else:
            out.append("")
    return "\n".join(out) + "\n"


def fetch_remote(url, range_header=None, timeout=25):
    headers = {
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }
    if range_header:
        headers["Range"] = range_header
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(req, timeout=timeout,
                                  context=ssl.create_default_context())


# --------------------------------------------------------------------------- #
# HTTP handler
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = "yqk-web/1.0"

    def log_message(self, fmt, *args):
        pass

    # -- plumbing --------------------------------------------------------- #
    def _send(self, body, ctype, status=200, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, status=200):
        self._send(json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8", status)

    def _arg(self, qs, name, default=None):
        return (qs.get(name) or [default])[0]

    # -- routing ---------------------------------------------------------- #
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Range")
        self.end_headers()

    def do_GET(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/api/home":
                self._json(home_data())
            elif path == "/api/category":
                ch = self._arg(qs, "channelId")
                if not ch:
                    self._json({"error": "缺少 channelId"}, 400)
                else:
                    try:
                        self._json(category_data(int(ch)))
                    except ValueError:
                        self._json({"error": "channelId 必须是数字"}, 400)
            elif path == "/api/search":
                q = (self._arg(qs, "q", "") or "").strip()
                if not q:
                    self._json({"error": "请输入关键字", "items": []})
                else:
                    self._json(search_data(q))
            elif path == "/api/detail":
                vid = self._arg(qs, "vodId")
                if not vid:
                    self._json({"error": "缺少 vodId"}, 400)
                else:
                    self._json(detail_data(vid))
            elif path == "/api/play":
                vid = self._arg(qs, "vodId")
                ep = self._arg(qs, "epId")
                kind = self._arg(qs, "kind")
                res = self._arg(qs, "res")
                if not vid:
                    self._json({"error": "缺少 vodId"}, 400)
                    return
                self._json(play_data(
                    vid,
                    int(ep) if ep not in (None, "", "null") else None,
                    int(kind) if kind not in (None, "", "null") else None,
                    int(res) if res not in (None, "", "null") else None,
                ))
            elif path == "/api/proxy":
                self._proxy(qs)
            elif path == "/api/img":
                self._img(qs)
            elif path == "/api/health":
                self._json({"ok": True})
            else:
                self._static(path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # keep the server alive; the UI shows the error
            try:
                self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            except Exception:
                pass

    # -- static ----------------------------------------------------------- #
    def _static(self, path):
        name = path.lstrip("/")
        if not name:
            name = "index.html"
        if name not in STATIC_FILES:
            self._send("not found", "text/plain; charset=utf-8", 404)
            return
        full = os.path.realpath(os.path.join(HERE, name))
        if not full.startswith(HERE + os.sep) or not os.path.isfile(full):
            self._send("not found", "text/plain; charset=utf-8", 404)
            return
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as f:
            data = f.read()
        cache = "no-cache" if full.endswith((".html", ".js", ".css")) else "public, max-age=86400"
        self._send(data, ctype, extra={"Cache-Control": cache})

    # -- image ------------------------------------------------------------ #
    def _img(self, qs):
        url = self._arg(qs, "url", "")
        if not url.startswith(("http://", "https://")):
            self._send("bad url", "text/plain; charset=utf-8", 400)
            return
        host = urllib.parse.urlparse(url).hostname or ""
        now = time.time()
        with IMG_LOCK:
            failed_at = FAILED_HOSTS.get(host)
            if failed_at is not None and now - failed_at < 600:
                self._send(PLACEHOLDER_SVG, "image/svg+xml",
                           extra={"Cache-Control": "no-store"})
                return
        try:
            with fetch_remote(url, timeout=6) as r:
                data = r.read(IMAGE_MAX + 1)
                if not data or len(data) > IMAGE_MAX:
                    raise ValueError("bad image size")
                ctype = r.headers.get("Content-Type") or "image/jpeg"
                if not ctype.lower().startswith("image/"):
                    raise ValueError("not an image")
            with IMG_LOCK:
                FAILED_HOSTS.pop(host, None)
            self._send(data, ctype, extra={"Cache-Control": "public, max-age=86400"})
        except Exception:
            with IMG_LOCK:
                FAILED_HOSTS[host] = now
            self._send(PLACEHOLDER_SVG, "image/svg+xml",
                       extra={"Cache-Control": "no-store"})

    # -- HLS proxy -------------------------------------------------------- #
    def _proxy(self, qs):
        url = self._arg(qs, "url", "")
        if not url.startswith(("http://", "https://")):
            self._send("bad url", "text/plain; charset=utf-8", 400)
            return
        rng = self.headers.get("Range")
        try:
            with fetch_remote(url, range_header=rng) as r:
                data = r.read()
                ctype = r.headers.get("Content-Type") or "application/octet-stream"
                status = r.status
                headers = {"Cache-Control": "no-store" if url.lower().split("?")[0].endswith(".m3u8")
                           else "public, max-age=60"}
                for k in ("Content-Range", "Accept-Ranges"):
                    if r.headers.get(k):
                        headers[k] = r.headers.get(k)
                manifest = (url.lower().split("?")[0].endswith(".m3u8")
                            or data[:7].lstrip() == b"#EXTM3U")
                if manifest:
                    text = data.decode("utf-8", "replace")
                    text = rewrite_manifest(text, url)
                    self._send(text, "application/vnd.apple.mpegurl; charset=utf-8",
                               extra={"Cache-Control": "no-store"})
                else:
                    self._send(data, ctype, status=status, extra=headers)
        except Exception as e:
            self._send(f"proxy error: {type(e).__name__}: {e}",
                       "text/plain; charset=utf-8", 502)


def main():
    ap = argparse.ArgumentParser(description="yqk local web UI")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--open", action="store_true", help="open the browser")
    args = ap.parse_args()

    print("[*] initializing yqk API...", flush=True)
    try:
        init_client()
    except SystemExit as e:
        print(f"[!] API init failed: {e}", file=sys.stderr)
        return 1
    print("[+] API ready", flush=True)

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"[+] serving {url}", flush=True)
    print("    Ctrl+C to stop", flush=True)
    if args.open:
        import webbrowser
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] stopped")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
