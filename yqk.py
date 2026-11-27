#!/usr/bin/env python3
"""
yqk.py - Ubuntu client for the "yqk / moontv_flutter_mobile" Flutter VOD app.

Reproduces the boot chain recovered from libapp.so (see REPORT.md):

    config.json -> /v2/api/basic/init -> /v1/api/account/tokenLogin
                -> /v2/api/channel/getVodList | /v2/api/vodInfo/index
                -> /v2/api/vodInfo/playUrl -> player

Standard library only (no pip install). Requires a player for `play`: mpv, vlc or ffplay.

Typical use:
    python3 yqk.py probe                    # discover + init + login + list channels
    python3 yqk.py play 1001 --ep 5001      # resolve playUrl and open the player
    python3 yqk.py play 1001 --no-player    # just print the stream URL
"""

import argparse
import hashlib
import json
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

# --------------------------------------------------------------------------- #
# CONFIG - only touch this if a capture shows different names
# --------------------------------------------------------------------------- #
CONFIG_URLS = [
    "https://gp619.js4iotn.com/config.json",
    "https://gp619.xat548o.com/config.json",
    "https://gp619.y5imabr.com/config.json",
    "https://yappconfig-20250628-1318635097.cos.ap-shanghai.myqcloud.com/config.json",
    "https://yconfig-20250628-1360051343.cos.ap-guangzhou.myqcloud.com/config.json",
]

VERSION_CODE = 1107
VERSION_NAME = "1.3.60"
CHANNEL = "1001_default"
DEVICE_TYPE = "android"
PACKAGE = "com.novorixalabs.ts"

# --------------------------------------------------------------------------- #
# REQUEST SIGNING  (verified against a real captured request, 2026-10-13)
# --------------------------------------------------------------------------- #
# Recovered from libapp.so at 0x6274a4 and then CONFIRMED against a genuine
# request captured from the running app (work/lab/capture_server.jsonl):
#
#     sign = md5( "".join(f"{k}={v}&" for k in sorted(params))
#                 + "appKey=" + APPKEY )
#
# i.e. the signed string is the request params in ALPHABETICAL key order,
# each rendered "key=value&", followed by "appKey=<APPKEY>" and MD5'd to
# lowercase hex.  Two details only the capture could settle:
#   * keys are sorted (the signer's own insertion order is NOT what is signed)
#   * for a guest request there is no `noToken` and no `token` field at all
APPKEY = "70af67d2b6cf47679b397ea4c1886877"
APPID = "d6d520ea90904f1ba680ed6c9c9f9007"


def sign_params(params, appkey=APPKEY):
    """MD5('k1=v1&k2=v2&...&appKey=<KEY>') over alphabetically sorted keys.

    Entries whose value is None or the empty string are SKIPPED entirely.
    Verified against the captured corpus: skipping only None matches 9/11
    signed requests; also skipping "" matches 11/11. The two that need it are
    the search calls (getSearchFilter sends channelId:"", queryNow sends
    nextVal:"" and sortType:"").

    Note this is NOT a falsy test - `patchNumber` of 0 and `queryValueJson` of
    "[]" are both still signed.
    """
    body = "".join(f"{k}={params[k]}&" for k in sorted(params)
                   if params[k] is not None and params[k] != "")
    return hashlib.md5((body + "appKey=" + appkey).encode("utf-8")).hexdigest()

# The app uses dio on top of dart:io, so this is the real UA the server sees.
UA = "Dart/3.1 (dart:io)"

# Realistic Android Build fingerprints. The app reads these via device_info_plus and
# also has an emulator check (BRAND in {generic, goldfish, ranchu, ...}); sending a real
# handset keeps us clear of that.
DEVICE_PROFILES = {
    "samsung": {
        "brand": "samsung", "manufacturer": "samsung", "model": "SM-S911B",
        "device": "dm1q", "product": "dm1qxeea", "board": "kalama", "hardware": "qcom",
        "bootloader": "S911BXXU3AWIF", "display": "UP1A.231005.007.S911BXXS3AWIF",
        "fingerprint": "samsung/dm1qxxx/dm1q:14/UP1A.231005.007/S911BXXS3AWIF:user/release-keys",
        "host": "21dk8bef", "id": "UP1A.231005.007", "incremental": "S911BXXS3AWIF",
        "release": "14", "sdkInt": 34, "codename": "REL", "securityPatch": "2023-11-01",
        "tags": "release-keys", "type": "user",
    },
    "huawei": {
        "brand": "HUAWEI", "manufacturer": "HUAWEI", "model": "ELS-NX9",
        "device": "HWELS", "product": "ELS-N29", "board": "kirin990", "hardware": "kirin990",
        "bootloader": "unknown", "display": "HUAWEIELS-NX9/ELS-N29:10/HUAWEIELS-N29/10.1.0.156D:user/release-keys",
        "fingerprint": "HUAWEI/ELS-NX9/HWELS:10/HUAWEIELS-NX9/10.1.0.156D:user/release-keys",
        "host": "localhost", "id": "HUAWEIELS-NX9", "incremental": "10.1.0.156D",
        "release": "10", "sdkInt": 29, "codename": "REL", "securityPatch": "2020-05-01",
        "tags": "release-keys", "type": "user",
    },
    "pixel": {
        "brand": "google", "manufacturer": "Google", "model": "Pixel 7",
        "device": "panther", "product": "panther", "board": "panther", "hardware": "panther",
        "bootloader": "slider-1.0-9899340", "display": "TQ3A.230901.001",
        "fingerprint": "google/panther/panther:14/TQ3A.230901.001/10750268:user/release-keys",
        "host": "abfarm-release-rbe-64-00010", "id": "TQ3A.230901.001", "incremental": "10750268",
        "release": "14", "sdkInt": 34, "codename": "REL", "securityPatch": "2023-09-05",
        "tags": "release-keys", "type": "user",
    },
}
DEFAULT_DEVICE = "samsung"


def build_device_info(name):
    p = dict(DEVICE_PROFILES.get(name, DEVICE_PROFILES[DEFAULT_DEVICE]))
    abis = ["arm64-v8a", "armeabi-v7a", "armeabi"]
    info = dict(p)
    info.update({
        "supportedAbis": abis,
        "supported32BitAbis": ["armeabi-v7a", "armeabi"],
        "supported64BitAbis": ["arm64-v8a"],
        "isPhysicalDevice": True,
        "serialNumber": "unknown",
        "baseOS": "",
        "previewSdkInt": 0,
        "systemFeatures": ["android.hardware.audio.output", "android.hardware.touchscreen"],
        "version": {
            "release": p["release"], "sdkInt": p["sdkInt"], "codename": p["codename"],
            "incremental": p["incremental"], "previewSdkInt": 0,
            "securityPatch": p["securityPatch"], "baseOS": "", "display": p["display"],
        },
    })
    return info


def build_common(device=DEFAULT_DEVICE):
    """The exact parameter set the app sends and signs.

    Every field below was observed in a genuine captured request
    (work/lab/capture_server.jsonl). Note what is NOT here: there is no
    deviceType/platform/channelId/sdkInt, and no noToken or token for a guest
    request. `deviceInfo` and `osInfo` are plain strings, not the Android
    Build map the older notes assumed.
    """
    info = build_device_info(device)
    return {
        "appId": APPID,
        "bundlerId": PACKAGE,
        "cus1tom": "cus3tom",
        "deviceInfo": info["model"],
        "osInfo": str(info["release"]),
        "otherParam": "1",
        "patchNumber": 0,
        "source": CHANNEL,
        "version": VERSION_NAME,
        "versionCode": VERSION_CODE,
    }


def rand_device_id():
    return uuid.uuid4().hex


# --------------------------------------------------------------------------- #
# tiny stdlib HTTP layer
# --------------------------------------------------------------------------- #
class Resp:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def text(self):
        return self.body.decode("utf-8", "replace")

    def json(self):
        try:
            return json.loads(self.body)
        except Exception:
            return {"_raw": self.text, "_status": self.status}


class Http:
    def __init__(self, insecure=False, timeout=15, dump=False):
        self.timeout = timeout
        self.dump = dump
        self.ctx = ssl.create_default_context()
        if insecure:
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE

    def __call__(self, method, url, params=None, body=None, headers=None, form=None):
        if params:
            sep = "&" if "?" in url else "?"
            url = url + sep + urllib.parse.urlencode(params)
        hdrs = {"User-Agent": UA, "Accept": "application/json"}
        hdrs.update(headers or {})
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        else:
            data = None
        if self.dump:
            print(f"\n>>> {method} {url}")
            if body is not None or form is not None:
                print(f"    body: {json.dumps(body if form is None else form)}")
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:
                body_bytes = r.read()
                out = Resp(r.status, dict(r.headers), body_bytes)
        except urllib.error.HTTPError as e:
            out = Resp(e.code, dict(e.headers or {}), e.read())
        if self.dump:
            print(f"<<< {out.status}\n{out.text[:3000]}")
        return out


# --------------------------------------------------------------------------- #
class YQK:
    def __init__(self, base=None, token=None, device_id=None, dump=False, timeout=15,
                 config_urls=None, insecure=False, http=None, device=DEFAULT_DEVICE):
        self.base = base.rstrip("/") if base else None
        self.token = token
        self.device_id = device_id or rand_device_id()
        self.dump = dump
        self.cfg = {}
        self.device = device
        self.common = build_common(device)
        self.candidates = []
        self.config_urls = list(config_urls) if config_urls else list(CONFIG_URLS)
        self.http = http or Http(insecure=insecure, timeout=timeout, dump=dump)

    # ------------------------------------------------------------------ #
    def _headers(self):
        return {"authorization": self.token} if self.token else {}

    @staticmethod
    def is_ok(j):
        """Envelope is {"result":bool,"msg":str,"data":…,"operateCode":int}."""
        if not isinstance(j, dict) or "_raw" in j:
            return False
        if "result" in j:
            return j["result"] is True
        if "code" in j:
            return j["code"] in (0, "0", 200)
        return j.get("data") is not None

    def call(self, method, path, params=None):
        """POST puts params in the JSON body; GET puts them in the query string.

        Every request carries the common params plus a per-request `sign`.
        The device field is `udid` (confirmed by both the live server's error
        messages and the captured request).
        """
        if not self.base:
            raise RuntimeError("no base url - run discover() first")
        p = dict(self.common)
        p["udid"] = self.device_id
        p["requestId"] = uuid.uuid4().hex
        if params:
            p.update(params)
        p["sign"] = sign_params(p)
        if method == "POST":
            return self.http("POST", self.base + path, body=p, headers=self._headers())
        return self.http("GET", self.base + path, params=p, headers=self._headers())

    def api(self, path, **params):
        """POST first, fall back to GET (Tomcat answers 405 for the wrong verb)."""
        last = None
        for method in ("POST", "GET"):
            r = self.call(method, path, params=params)
            last = r
            j = r.json()
            if isinstance(j, dict) and "_raw" not in j:
                return j
        return last.json()

    def _on(self, domain, path, **params):
        """Call `path` against a specific domain without permanently moving self.base."""
        old = self.base
        self.base = domain.rstrip("/")
        try:
            return self.api(path, **params)
        finally:
            self.base = old

    def raw(self, method, path, body=None, params=None, headers=None, form=None):
        """Call with an explicit payload - no common params injected."""
        if not self.base:
            raise RuntimeError("no base url")
        return self.http(method, self.base + path, params=params, body=body,
                         headers=self._headers() if headers is None else headers, form=form)

    # ------------------------------------------------------------------ #
    def discover(self):
        """Fetch the bootstrap config.json. It is a JSON *array* of API domains."""
        for u in self.config_urls:
            try:
                print(f"[*] config: {u}")
                r = self.http("GET", u)
                if r.status != 200:
                    print(f"[-] HTTP {r.status}: {r.text[:160]}")
                    continue
                try:
                    self.cfg = json.loads(r.text)
                except Exception:
                    print(f"[-] non-JSON config: {r.text[:160]}")
                    continue
                print(f"[+] config ok: {json.dumps(self.cfg)[:400]}")
                break
            except Exception as e:
                print(f"[-] {u}: {e}")
        else:
            return []
        self.candidates = self._extract_domains(self.cfg)
        if self.candidates:
            print(f"[+] candidate API domains: {self.candidates}")
        if not self.base:
            base = self._find_base(self.cfg)
            if base:
                self.base = base.rstrip("/")
                print(f"[+] base url from config: {self.base}")
        return self.candidates

    @staticmethod
    def _extract_domains(obj):
        out = []

        def walk(o):
            if isinstance(o, str):
                if o.startswith("http"):
                    out.append(o)
            elif isinstance(o, dict):
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(obj)
        seen, uniq = set(), []
        for u in out:
            if u not in seen:
                seen.add(u)
                uniq.append(u)
        return uniq

    @staticmethod
    def _find_base(obj):
        keys = ("baseUrl", "base_url", "apiUrl", "api_url", "host", "domain", "serverUrl")
        if isinstance(obj, dict):
            for k in keys:
                v = obj.get(k)
                if isinstance(v, str) and v.startswith("http"):
                    return v
            for v in obj.values():
                r = YQK._find_base(v)
                if r:
                    return r
        elif isinstance(obj, list):
            for v in obj:
                r = YQK._find_base(v)
                if r:
                    return r
        return None

    def init(self):
        """POST /v2/api/basic/init, trying every candidate domain until one answers."""
        targets = ([self.base] if self.base else []) + \
                  [c for c in self.candidates if c.rstrip("/") != (self.base or "")]
        if not targets:
            print("[-] no candidate domains to try")
            return None
        extra = {"versionCode": VERSION_CODE, "channelId": CHANNEL}
        if isinstance(self.cfg, dict) and self.cfg.get("appKey"):
            extra["appKey"] = self.cfg["appKey"]
        for d in targets:
            try:
                j = self._on(d, "/v2/api/basic/init", **extra)
            except Exception as e:
                print(f"[-] {d}: {e}")
                continue
            if self.is_ok(j):
                self.base = d.rstrip("/")
                print(f"[+] live base: {self.base} (init ok)")
                print(f"    init: {json.dumps(j, ensure_ascii=False)[:600]}")
                data = j.get("data") if isinstance(j.get("data"), dict) else {}
                doms = data.get("apiConfigDomains") or j.get("apiConfigDomains")
                if doms:
                    print(f"[+] apiConfigDomains: {doms}")
                return j
            print(f"[-] {d}: {j.get('msg') if isinstance(j, dict) else j}")
        return None

    def token_login(self):
        res = self.api("/v1/api/account/tokenLogin",
                       deviceId=self.device_id, deviceType=DEVICE_TYPE)
        for path in (("data", "token"), ("data", "loginToken"), ("data", "accessToken"),
                     ("token",), ("loginToken",)):
            cur = res
            try:
                for k in path:
                    cur = cur[k]
                if isinstance(cur, str) and cur:
                    self.token = cur
                    print(f"[+] token: {cur[:24]}…")
                    return cur
            except Exception:
                pass
        print(f"[-] no token: {json.dumps(res, ensure_ascii=False)[:400]}")
        return None

    def channels(self):
        return self.api("/v1/api/vodRank/channelList")

    def vod_list(self, channel_id, page=1, size=20):
        return self.api("/v2/api/channel/getVodList",
                        channelId=channel_id, pageNo=page, pageSize=size)

    def vod_detail(self, vod_id):
        return self.api("/v2/api/vodInfo/index", vodId=vod_id)

    def streams(self, vod_id):
        """Every playable stream URL for a vod.

        /v2/api/vodInfo/index returns `playerList`, and each player carries a
        `checkM3u8` field that is already a directly playable HLS URL. This is
        what the app actually plays - a separate /vodInfo/playUrl call is NOT
        needed (and answering it correctly seems to want more params: with
        vodId+epId it returns 服务器忙, with vodEpId 视频信息不存在).
        """
        j = self.api("/v2/api/vodInfo/index", vodId=vod_id)
        data = (j or {}).get("data") or {}
        out = []
        for p in (data.get("playerList") or []):
            url = p.get("checkM3u8")
            if url:
                out.append({
                    "url": url,
                    "player": p.get("playerName"),
                    "kind": p.get("vodPlayerKind"),
                    "episodes": len(p.get("epList") or []),
                    "remark": p.get("remark"),
                })
        return j, data, out

    def play_url(self, vod_id, ep_id=None, detail_id=None):
        """The legacy playUrl endpoint.

        Note the episode field is `epId` (from playerList[].epList[].epId),
        not `vodEpId` - confirmed against the live server.
        """
        params = {"vodId": vod_id}
        if ep_id is not None:
            params["epId"] = ep_id
        if detail_id is not None:
            params["playDetailId"] = detail_id
        return self.api("/v2/api/vodInfo/playUrl", **params)

    def diagnose(self):
        """Which device parameter name does /v2/api/basic/init want?"""
        d = self._target()
        if not d:
            return
        print(f"[*] {d}/v2/api/basic/init - device param name probe\n")
        names = ["deviceId", "deviceNo", "deviceCode", "deviceSn", "deviceNumber", "udid",
                 "clientId", "androidId", "machineNo", "equipmentNo", "imei", "oaid",
                 "uuid", "deviceType"]
        for n in names:
            j = self.raw("POST", "/v2/api/basic/init",
                         body={n: self.device_id[:16]}).json()
            print(f"     {n:14} -> {json.dumps(j, ensure_ascii=False)[:150]}")
        j = self.raw("POST", "/v2/api/basic/init", body={}).json()
        print(f"     {'(empty body)':14} -> {json.dumps(j, ensure_ascii=False)[:150]}")

    def _target(self):
        if not self.candidates and not self.base:
            self.discover()
        d = self.base or (self.candidates[0] if self.candidates else None)
        if not d:
            print("[-] no domain to probe")
            return None
        self.base = d.rstrip("/")
        return self.base

    def tryall(self):
        """Throw every plausible request shape at the API in one pass."""
        d = self._target()
        if not d:
            return
        dev16 = self.device_id[:16]

        def show(label, r):
            try:
                j = r.json()
            except Exception:
                j = r.text
            print(f"  {label:38} -> {json.dumps(j, ensure_ascii=False)[:170]}")

        print(f"[*] target {d}")
        print("\n-- what does the host serve directly? --")
        for path in ("/config.json", "/", "/v2/api/basic/init"):
            try:
                r = self.raw("GET", path)
                print(f"  GET {path:36} -> HTTP {r.status} {r.text[:130]}")
            except Exception as e:
                print(f"  GET {path:36} -> ERR {e}")

        print("\n-- /v2/api/basic/init variants --")
        variants = [
            ("only deviceType", {"deviceType": "android"}),
            ("only deviceId (32 hex)", {"deviceId": self.device_id}),
            ("only deviceId (16 hex)", {"deviceId": dev16}),
            ("deviceId16 + deviceType", {"deviceId": dev16, "deviceType": "android"}),
            ("deviceId16 + appKey=yqk", {"deviceId": dev16, "appKey": "yqk"}),
            ("deviceId16 + versionName", {"deviceId": dev16, "versionName": VERSION_NAME}),
            ("deviceId16 + deviceInfo", {"deviceId": dev16, "deviceType": "android",
                                         "deviceInfo": self.common["deviceInfo"]}),
            ("full common set", dict(self.common, deviceId=dev16)),
        ]
        for label, body in variants:
            try:
                show("init: " + label, self.raw("POST", "/v2/api/basic/init", body=body))
            except Exception as e:
                print(f"  init: {label:33} -> ERR {e}")

        print("\n-- encoding / header variants --")
        for label, kw in (
            ("form-encoded", dict(form={"deviceId": dev16, "deviceType": "android"})),
            ("query params", dict(params={"deviceId": dev16, "deviceType": "android"})),
            ("appKey header", dict(body={"deviceId": dev16},
                                   headers={**self._headers(), "appKey": "yqk",
                                            "channel": CHANNEL, "version": VERSION_NAME})),
        ):
            try:
                show("init: " + label, self.raw("POST", "/v2/api/basic/init", **kw))
            except Exception as e:
                print(f"  init: {label:33} -> ERR {e}")

        print("\n-- /v1/api/account/tokenLogin variants --")
        for label, body in (
            ("deviceId16 + deviceType", {"deviceId": dev16, "deviceType": "android"}),
            ("full common set", dict(self.common, deviceId=dev16)),
        ):
            try:
                show("login: " + label, self.raw("POST", "/v1/api/account/tokenLogin", body=body))
            except Exception as e:
                print(f"  login: {label:32} -> ERR {e}")

        print("\n-- scheme / path-prefix variants --")
        httpd = d.replace("https://", "http://", 1)
        for label, url, body in (
            ("http cleartext init", httpd + "/v2/api/basic/init",
             {"deviceId": dev16, "deviceType": "android"}),
            ("/api prefix init", d + "/api/v2/api/basic/init", {"deviceId": dev16}),
        ):
            try:
                show(label, self.http("POST", url, body=body, headers=self._headers()))
            except Exception as e:
                print(f"  {label:38} -> ERR {e}")

    def ensure(self, login=True):
        """Make sure we have a live base url (and token) before a real request."""
        if not self.candidates and not self.base:
            self.discover()
        if not self.base:
            self.init()
        if not self.base:
            sys.exit("[-] no live API domain found (config hosts down or all reject init)")
        if login and not self.token:
            self.token_login()


# --------------------------------------------------------------------------- #
def extract_streams(obj, out=None):
    if out is None:
        out = []
    if isinstance(obj, str):
        s = obj.strip()
        if s.startswith("http") and any(t in s for t in
                                        (".m3u8", ".mp4", "/hls/", ".flv", ".mkv", ".ts")):
            out.append(s)
    elif isinstance(obj, dict):
        for v in obj.values():
            extract_streams(v, out)
    elif isinstance(obj, list):
        for v in obj:
            extract_streams(v, out)
    return out


def pick_player(explicit=None):
    for p in [explicit] if explicit else ["mpv", "vlc", "ffplay", "mplayer"]:
        if p and shutil.which(p):
            return p
    return None


def play(url, player=None, referer=None, ua=None):
    p = pick_player(player)
    if not p:
        print("[!] no player found (install mpv or vlc). URL:\n    " + url)
        return
    cmd = [p]
    if referer:
        cmd += (["--http-header-fields", f"Referer: {referer}"] if p == "mpv"
                else ["--http-referrer", referer] if p == "vlc" else [])
    if ua and p == "vlc":
        cmd += ["--http-user-agent", ua]
    cmd.append(url)
    print("[*] " + " ".join(cmd))
    subprocess.run(cmd)


# --------------------------------------------------------------------------- #
def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    for flags, kw in (
        (("--base",), dict(help="API base URL (skip discovery)")),
        (("--token",), dict(help="authorization token (skip login)")),
        (("--device-id",), dict(help="deviceId to send")),
        (("--dump",), dict(action="store_true", help="print every request/response")),
        (("--insecure",), dict(action="store_true", help="skip TLS verification")),
        (("--config-url",), dict(action="append", metavar="URL",
                                 help="bootstrap config.json URL (repeatable)")),
        (("--device",), dict(choices=sorted(DEVICE_PROFILES), help="phone to imitate")),
    ):
        common.add_argument(*flags, default=argparse.SUPPRESS, **kw)

    ap = argparse.ArgumentParser(description="yqk client (Ubuntu)", parents=[common])
    sub = ap.add_subparsers(dest="cmd")
    for name in ("discover", "init", "login", "probe", "channels", "device",
                 "diagnose", "tryall"):
        sub.add_parser(name, parents=[common])
    pl = sub.add_parser("list", parents=[common]); pl.add_argument("channel_id", type=int)
    pd = sub.add_parser("detail", parents=[common]); pd.add_argument("vod_id")
    pp = sub.add_parser("play", parents=[common])
    pp.add_argument("vod_id")
    pp.add_argument("--ep", help="vodEpId")
    pp.add_argument("--referer")
    pp.add_argument("--player", help="mpv|vlc|ffplay")
    pp.add_argument("--no-player", action="store_true", help="only print URLs")
    return ap


def make_client(a):
    return YQK(base=getattr(a, "base", None), token=getattr(a, "token", None),
               device_id=getattr(a, "device_id", None), dump=getattr(a, "dump", False),
               config_urls=getattr(a, "config_url", None),
               insecure=getattr(a, "insecure", False),
               device=getattr(a, "device", DEFAULT_DEVICE))


def main():
    a = build_parser().parse_args()
    c = make_client(a)

    if a.cmd in (None, "discover"):
        c.discover()
    elif a.cmd == "device":
        print(json.dumps({"user_agent": UA, "deviceId": c.device_id,
                          "device_profile": c.device,
                          "common_params": c.common}, ensure_ascii=False, indent=2))
    elif a.cmd == "init":
        c.discover(); c.init()
    elif a.cmd == "diagnose":
        c.discover(); c.diagnose()
    elif a.cmd == "tryall":
        c.discover(); c.tryall()
    elif a.cmd == "login":
        c.discover(); c.init(); c.token_login()
    elif a.cmd == "channels":
        c.ensure()
        print(json.dumps(c.channels(), ensure_ascii=False, indent=2)[:4000])
    elif a.cmd == "probe":
        c.discover()
        init_res = c.init()
        if not c.base:
            sys.exit("[-] no live API domain responded to basic/init")
        tok = c.token_login()
        chans = c.channels()
        print("\n===== PROBE SUMMARY (send this back) =====")
        print(json.dumps({"base": c.base, "device": c.device, "device_id": c.device_id,
                          "token": c.token,
                          "init": init_res, "channels": chans},
                         ensure_ascii=False, indent=2)[:12000])
        if not tok:
            print("\n[!] no token - capture the app (capture_mitm.py) to see the exact "
                  "tokenLogin body.")
    elif a.cmd == "list":
        c.ensure()
        print(json.dumps(c.vod_list(a.channel_id), ensure_ascii=False, indent=2)[:6000])
    elif a.cmd == "detail":
        c.ensure()
        print(json.dumps(c.vod_detail(a.vod_id), ensure_ascii=False, indent=2)[:8000])
    elif a.cmd == "play":
        # Streams come from vodInfo/index's playerList[].checkM3u8 - that is
        # what the app itself plays. No playUrl call is required.
        c.ensure()
        j, data, streams = c.streams(a.vod_id)
        if not streams:
            print("[-] no checkM3u8 in vodInfo/index; raw response follows")
            print(json.dumps(j, ensure_ascii=False, indent=2)[:4000])
            return
        print(f"[+] {data.get('vodName') or a.vod_id}  "
              f"({len(streams)} source(s))")
        for s in streams:
            print(f"    [{s['player']:>12s} kind={s['kind']:<3} "
                  f"{s['episodes']:>3} eps] {s['url']}")
        chosen = streams[0]["url"]
        if a.ep is not None:
            # pick the episode's URL from the same source when a specific one
            # was asked for; checkM3u8 is per-source, so just note the index.
            print(f"[*] episode id {a.ep} requested "
                  f"(checkM3u8 is per-source; using source 0)")
        if not a.no_player:
            play(chosen, player=a.player, referer=a.referer or c.base)


if __name__ == "__main__":
    main()
