"""Live Wego HTTP client. Runtime inputs never come from captured trace files.

Run with .venv\\Scripts\\python.exe test.py. curl_cffi is the sole dependency.
The Node bridge is a persistent JSONL child: start -> request/response -> result.
Only a result containing real flights from a newly created search is success.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from http.cookies import SimpleCookie
from http.cookiejar import Cookie
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

ORIGIN = "https://www.wego.com"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) Gecko/20100101 Firefox/161.0"
PAYMENT_METHOD_IDS = [3, 5, 6, 7, 10, 13, 15, 209]
RECORDED_COOKIE_NAMES = ["cf_clearance", "__cf_bm", "wego_cf_bot", "cf_chl_rc_ni",
                         "wego_analytics_client_id", "wego_bucketing_id", "wego_analytics_client_session_id",
                         "wego_visits_cnt", "_dd_s", "h_wego_client_id", "h_wego_bucketing_id",
                         "wego_genzo_identifier_id", "forterToken", "g_state"]
ROOT = Path(__file__).resolve().parent
LIVE = ROOT / "live"


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class LiveFailure(Exception):
    def __init__(self, stage, reason, details=None):
        super().__init__(reason)
        self.stage, self.reason, self.details = stage, reason, details or {}


def page_url(args):
    route = f"c{args.origin.lower()}-c{args.destination.lower()}-{args.outbound}:c{args.destination.lower()}-c{args.origin.lower()}-{args.inbound}"
    return f"{ORIGIN}/flights/searches/{route}/economy/1a:0c:0i?" + urlencode({
        "ulang": "zh-hk", "sort": "score", "order": "desc",
        "payment_methods": ",".join(map(str, PAYMENT_METHOD_IDS)),
    })


def api_headers(referer, *, init=False, create=False, context=None):
    headers = {
        "Host": "www.wego.com", "User-Agent": USER_AGENT,
        "Accept": "application/json" if init else "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br, zstd", "Referer": referer,
        "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin", "Priority": "u=4", "TE": "trailers",
    }
    if not init:
        headers["Content-Type"] = "application/json"
    if context and not init:
        headers["X-Wego-Genzo-Identifier-Id"] = context["genzoIdentifierId"]
    if create:
        headers.update({
            "Origin": ORIGIN, "X-Wego-Client-Id": context["clientId"],
            "X-Wego-Bucketing-Id": context["bucketingId"],
            "X-Wego-Session-Id": context["sessionId"],
            "X-Wego-Site-Code": "US", "Partner-Debug-Key": "",
        })
    return headers


def search_body(args):
    return {
        "paymentMethodIds": PAYMENT_METHOD_IDS,
        "search": {
            "adultsCount": 1, "appType": "WEB_APP", "cabin": "economy",
            "childrenCount": 0, "clientCreatedAt": utc_now(),
            "currencyCode": "USD", "deviceType": "DESKTOP", "infantsCount": 0,
            "legs": [
                {"outboundDate": args.outbound, "departureCityCode": args.origin, "arrivalCityCode": args.destination},
                {"outboundDate": args.inbound, "departureCityCode": args.destination, "arrivalCityCode": args.origin},
            ],
            "locale": "zh-hk", "shopcashClickId": "", "showWegoFares": True,
            "siteCode": "US", "userLoggedIn": False, "showWegoFaresOnly": False,
            "showOfferEngineFares": False,
        },
        "providersRestriction": {"codes": [], "type": "BL"},
    }


def response_kind(response):
    text = response.text[:30000]
    bootstrap = "_cf_chl_opt" in text or bool(re.search(r"challenge-platform/[^\"']*/orchestrate/", text))
    if response.status_code == 403 and "sorry, you have been blocked" in text.lower() and not bootstrap:
        return "hard_block"
    if bootstrap or response.headers.get("cf-mitigated") == "challenge":
        return "challenge"
    return "http_error" if response.status_code >= 400 else "response"


class LiveHTTP:
    def __init__(self, timeout, run_id, proxy=None, tls_profile=None):
        try:
            from curl_cffi import requests
            from curl_cffi.const import CurlInfo
        except ImportError as exc:
            raise LiveFailure("dependency", "curl_cffi is missing; use .venv\\Scripts\\python.exe or install curl_cffi") from exc
        # Keep one real cookie jar throughout page -> challenge -> init -> search.
        # No historical cookie files and no additional proxy are loaded.
        self.info_keys = {name: getattr(CurlInfo, name) for name in [
            "STARTTRANSFER_TIME", "PRETRANSFER_TIME", "TOTAL_TIME", "SIZE_DOWNLOAD_T", "HEADER_SIZE",
        ]}
        # curl_cffi 0.17.0 session.py:448-449 copies requested CurlInfo values to Response.infos.
        self.session = requests.Session(http_version="v2", default_headers=False, proxy=proxy,
                                        curl_infos=list(self.info_keys.values()), impersonate=tls_profile)
        self.timeout, self.run_id = timeout, run_id
        self.tls_profile = tls_profile
        self.events = []
        self.local_storage = {}

    def cookies(self):
        return [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path,
                 "secure": c.secure, "expires": c.expires,
                 "httpOnly": c.has_nonstandard_attr("HttpOnly")}
                for c in self.session.cookies.jar]

    def cookie_value(self, name):
        applicable = [c for c in self.session.cookies.jar if c.name == name and
                      "www.wego.com".endswith(c.domain.lstrip("."))]
        return max(applicable, key=lambda c: len(c.path)).value if applicable else None

    def accept_node_cookies(self, cookies):
        if isinstance(cookies, dict):
            cookies = [{"name": k, "value": v} for k, v in cookies.items()]
        for item in cookies or []:
            if isinstance(item, str):
                parsed = SimpleCookie()
                parsed.load(item)
                items = [{"name": k, "value": v.value, "domain": v["domain"] or "www.wego.com",
                          "path": v["path"] or "/", "secure": bool(v["secure"])} for k, v in parsed.items()]
            else:
                items = [item]
            for c in items:
                domain = c.get("domain") or "www.wego.com"
                if not (domain.lstrip(".") == "wego.com" or domain.lstrip(".").endswith(".wego.com")):
                    raise LiveFailure("node", "Node returned a cookie for an unrelated domain")
                # curl_cffi Cookies.set defaults to HttpOnly, which would hide a
                # JS-created cookie from document.cookie on the next Node call.
                expires = int(c["expires"]) if c.get("expires") is not None else None
                rest = {"HttpOnly": None} if c.get("httpOnly") else {}
                if c.get("sameSite"):
                    rest["SameSite"] = c["sameSite"]
                self.session.cookies.jar.set_cookie(Cookie(
                    version=0, name=c["name"], value=str(c["value"]),
                    port=None, port_specified=False, domain=domain,
                    domain_specified=True, domain_initial_dot=domain.startswith("."),
                    path=c.get("path") or "/", path_specified=True,
                    secure=bool(c.get("secure")), expires=expires, discard=expires is None,
                    comment=None, comment_url=None, rest=rest, rfc2109=False,
                ))

    def request(self, stage, method, url, *, headers=None, body=None, timeout=None):
        headers = dict(headers or {})
        # Cookie and Content-Length are computed from this session and the final bytes.
        headers = {k: v for k, v in headers.items() if k.lower() not in {"cookie", "content-length"}}
        if isinstance(body, str):
            body = body.encode("utf-8")
        if body is not None:
            headers["Content-Length"] = str(len(body))
        event = {"stage": stage, "method": method, "url": url,
                 "request_header_names": list(headers),
                 "request_cookie_names": sorted({c["name"] for c in self.cookies()}),
                 "request_body_bytes": len(body or b"")}
        if event["request_cookie_names"]:
            event["request_header_names"].append("Cookie")
        request_epoch_ms = time.time_ns() / 1_000_000
        try:
            response = self.session.request(method, url, headers=headers, data=body,
                                            timeout=self.timeout if timeout is None else timeout, allow_redirects=True)
        except Exception as exc:
            event.update(status="network_error", error=str(exc))
            self.events.append(event)
            self.save_events()
            raise LiveFailure(stage, "network_error", {"error": str(exc)}) from exc
        event.update(status=response.status_code, response_body_bytes=len(response.content),
                     content_type=response.headers.get("content-type"),
                     cf_mitigated=response.headers.get("cf-mitigated"),
                     response_cookie_names=sorted({c["name"] for c in self.cookies()}))
        # Original module 51576 writes this response header as JSON localStorage.
        # Cookie updates are independent and must never be substituted for this value.
        response_url = urlparse(response.url)
        genzo = response.headers.get("x-wego-genzo-identifier-id")
        if response_url.hostname == "srv.wego.com" and response_url.path.startswith("/genzo/v3/") and response.status_code != 422 and genzo:
            self.local_storage["genzoIdentifierId"] = json.dumps(genzo, ensure_ascii=False, separators=(",", ":"))
            event["current_genzo_storage_updated"] = True
        infos = {name: response.infos.get(key) for name, key in self.info_keys.items()}
        absent = [name for name, value in infos.items() if not isinstance(value, (int, float))]
        response.live_performance = None
        response.live_timing = None
        if absent:
            event["performance_gap"] = {"missing_curl_info": absent}
        else:
            entry = {
                "entryType": "navigation" if stage == "page" else "resource", "name": response.url,
                "startTime": 0, "requestStart": infos["PRETRANSFER_TIME"] * 1000,
                "responseStart": infos["STARTTRANSFER_TIME"] * 1000,
                "responseEnd": infos["TOTAL_TIME"] * 1000,
                # Navigation is handed to Node before a page load event has completed.
                "duration": 0 if stage == "page" else infos["TOTAL_TIME"] * 1000,
                "transferSize": infos["SIZE_DOWNLOAD_T"] + infos["HEADER_SIZE"],
                "encodedBodySize": infos["SIZE_DOWNLOAD_T"],
            }
            response.live_performance = {"timeOrigin": request_epoch_ms, "entries": [entry]}
            response.live_timing = {"timeOrigin": request_epoch_ms, **entry}
            event["curl_timing"] = infos
            event["performance"] = response.live_performance
            event["timing_mapping"] = {
                "requestStart": "libcurl PRETRANSFER_TIME (ready to start transfer)",
                "responseStart": "libcurl STARTTRANSFER_TIME", "responseEnd": "libcurl TOTAL_TIME",
                "transferSize": "libcurl SIZE_DOWNLOAD_T + HEADER_SIZE; not verified as browser HTTP/2 wire size",
                "redirect_count": response.redirect_count,
            }
        self.events.append(event)
        self.save_events()
        artifact = "node-response" if stage.startswith("node:") else stage
        (LIVE / f"{artifact}.body").write_bytes(response.content)
        response_headers = {k: ("<redacted>" if k.lower() == "set-cookie" else v)
                            for k, v in response.headers.items()}
        write_json(LIVE / f"{artifact}.meta.json", {
            "run_id": self.run_id, "captured_at": utc_now(), "url": response.url,
            "status": response.status_code, "headers": response_headers,
            "cookie_names": event["response_cookie_names"],
            "performance": response.live_performance, "curl_timing": infos,
        })
        return response

    def save_events(self):
        write_json(LIVE / "requests.json", {"run_id": self.run_id, "requests": self.events})
        rows = []
        for event in self.events:
            if event["stage"] not in {"init", "create", "results"}:
                continue
            stage = event["stage"]
            placeholder = dict.fromkeys(["clientId", "bucketingId", "sessionId", "genzoIdentifierId"], "<current>")
            expected = api_headers("<current-page>", init=stage == "init", create=stage == "create", context=placeholder)
            expected["Cookie"] = "<current-jar>"
            actual = {name.lower() for name in event["request_header_names"]}
            rows.append({"stage": stage,
                         "missing_header_names": sorted(name for name in expected if name.lower() not in actual),
                         "extra_header_names": sorted(name for name in event["request_header_names"]
                                                     if name.lower() not in {k.lower() for k in expected} and name.lower() != "content-length"),
                         "current_cookie_names": event["request_cookie_names"],
                         "recorded_cookie_names_absent": sorted(set(RECORDED_COOKIE_NAMES) - set(event["request_cookie_names"])),
                         "http_status": event["status"]})
        write_json(LIVE / "request_surface_diff.json", {"run_id": self.run_id, "requests": rows,
                   "validation_scope": "Client-side declared header-name check using the same contract builder; not an independent wire capture",
                   "not_validated": ["header values", "header order", "HTTP/2 pseudoheader order", "TLS fingerprint", "server-required cookie subset"],
                   "transport": "HTTP/2 requested; Host mapped to :authority; Cookie jar and Content-Length computed by client",
                   "user_agent": USER_AGENT, "tls_browser_fingerprint": self.tls_profile or "curl_cffi default",
                   "tls_equivalence": "No claim of exact equivalence to captured Firefox 161; selected profile is explicit",
                   "note": "Header names are compared against the observed endpoint contract. Absent cookie names are reference differences, not claims that every cookie is required. Values come only from this run; no old cookie values are loaded."})


class BusinessRuntime:
    """Run the original outer business selectors using only this session's state."""

    def __init__(self, client, args, url):
        self.client, self.args, self.url = client, args, url
        self.events = []

    def context(self, stage, init_response=None):
        entry = ROOT / "runtime" / "business.code.js"
        message = {"action": "bootstrap" if stage == "bootstrap" else "context",
                   "url": self.url, "run_id": self.client.run_id,
                   "cookies": self.client.cookies(), "localStorage": self.client.local_storage,
                   "initResponse": init_response}
        try:
            completed = subprocess.run(["node", str(entry)], input=json.dumps(message, ensure_ascii=False),
                                       capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LiveFailure("business_runtime", "node_execution_failed", {"error": str(exc)}) from exc
        (LIVE / "business.stderr.log").write_text(completed.stderr, encoding="utf-8")
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise LiveFailure("business_runtime", "invalid_node_json", {"returncode": completed.returncode}) from exc
        if completed.returncode or result.get("status") != "ok":
            raise LiveFailure("business_runtime", "runtime_gap", {"error": result.get("error")})
        self.client.accept_node_cookies(result.get("cookies"))
        self.client.local_storage = result.get("localStorage") or {}
        context = result.get("business_context") or {}
        required = ["clientId", "sessionId", "genzoIdentifierId"] + ([] if stage == "bootstrap" else ["bucketingId"])
        missing = [key for key in required if not context.get(key)]
        if missing:
            raise LiveFailure("business_runtime", "current_runtime_values_missing", {"missing_fields": missing})
        self.events.append({"stage": stage, "sources": result.get("sources"),
                            "cookie_names_written": [cookie["name"] for cookie in result.get("cookies") or []],
                            "storage_keys": sorted(self.client.local_storage), "events": result.get("events")})
        write_json(LIVE / "business_runtime.json", {"run_id": self.client.run_id, "calls": self.events})
        return context


class NodeBridge:
    """One Node process per run; response messages keep the original JS closures."""

    def __init__(self, client, args):
        self.client, self.args = client, args
        self.process = None
        self.messages = queue.Queue()
        self.context = {}

    def _send(self, data):
        self.process.stdin.write(json.dumps(data, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def _read(self, stream, kind):
        for line in stream:
            self.messages.put((kind, line))
        self.messages.put((kind + "_closed", ""))

    def start(self, response):
        if not self.args.node_entry.is_file():
            return {"status": "blocked", "error": "Node entry is missing"}
        if response.live_performance is None:
            return {"status": "runtime_gap", "error": "Current HTTP performance inputs are unavailable"}
        if self.process is None:
            self.process = subprocess.Popen(["node", str(self.args.node_entry), "--bridge"],
                                            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
            for stream, kind in [(self.process.stdout, "stdout"), (self.process.stderr, "stderr")]:
                threading.Thread(target=self._read, args=(stream, kind), daemon=True).start()
        self._send({"action": "start", "url": response.url, "html": response.text,
                    "headers": dict(response.headers), "cookies": self.client.cookies(),
                    "run_id": self.client.run_id, "userAgent": USER_AGENT,
                    "business_context": self.context, "performance": response.live_performance,
                    "localStorage": self.client.local_storage})
        deadline = time.monotonic() + self.args.bridge_timeout
        requests_seen = 0
        with (LIVE / "node.stderr.log").open("w", encoding="utf-8") as errlog:
            while time.monotonic() < deadline:
                try:
                    kind, line = self.messages.get(timeout=min(1, max(0.01, deadline - time.monotonic())))
                except queue.Empty:
                    continue
                if kind == "stderr":
                    errlog.write(line)
                    errlog.flush()
                    continue
                if kind == "stdout_closed":
                    return {"status": "blocked", "error": "Node closed stdout before returning a result"}
                if kind != "stdout":
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    errlog.write("[non-JSON stdout] " + line)
                    continue
                if message.get("type") == "result":
                    self.client.accept_node_cookies(message.get("cookies"))
                    if isinstance(message.get("localStorage"), dict):
                        self.client.local_storage.update(message["localStorage"])
                    self.context.update(message.get("business_context") or message.get("context") or {})
                    return message
                if message.get("type") != "request":
                    continue
                requests_seen += 1
                if requests_seen > 100:
                    raise LiveFailure("node", "Node request limit exceeded")
                target = urljoin(response.url, message["url"])
                parsed = urlparse(target)
                allowed = (parsed.hostname == "wego.com" or (parsed.hostname or "").endswith(".wego.com")
                           or parsed.hostname == "challenges.cloudflare.com")
                if parsed.scheme != "https" or not allowed:
                    self._send({"action": "response", "id": message["id"], "status": 0,
                                "headers": {}, "body": "", "url": target,
                                "error": "Bridge allows only Wego and the Cloudflare challenge origin"})
                    continue
                method = str(message.get("method", "GET")).upper()
                if method not in {"GET", "HEAD", "POST", "OPTIONS"}:
                    raise LiveFailure("node", "Unsupported Node HTTP method")
                self.client.accept_node_cookies(message.get("cookies"))
                req_body = message.get("body")
                if message.get("bodyEncoding") == "base64" and req_body is not None:
                    req_body = base64.b64decode(req_body)
                elif isinstance(req_body, (dict, list)):
                    req_body = json.dumps(req_body, separators=(",", ":"), ensure_ascii=False)
                headers = {"User-Agent": USER_AGENT, "Accept": "*/*", "Referer": response.url,
                           "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip, deflate, br, zstd"}
                headers.update(message.get("headers") or {})
                try:
                    result = self.client.request(f"node:{message['id']}", method, target,
                                                 headers=headers, body=req_body,
                                                 timeout=min(self.client.timeout, max(0.01, deadline - time.monotonic())))
                    reply = {"action": "response", "id": message["id"], "status": result.status_code,
                             "headers": dict(result.headers), "body": result.text, "url": result.url,
                             "cookies": self.client.cookies(), "timing": result.live_timing}
                except LiveFailure as exc:
                    reply = {"action": "response", "id": message["id"], "status": 0,
                             "headers": {}, "body": "", "url": target, "error": str(exc)}
                self._send(reply)
        self.close()
        return {"status": "blocked", "error": "Node bridge timeout", "requests_executed": requests_seen}

    def close(self):
        if self.process and self.process.poll() is None:
            try:
                self._send({"action": "stop"})
                self.process.wait(timeout=1)
                return
            except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
                self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


def response_json(response, stage):
    try:
        payload = response.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise LiveFailure(stage, "non_json_response", {
            "http_status": response.status_code, "content_type": response.headers.get("content-type"),
            "classification": response_kind(response),
            "cloudflare_page": "cloudflare" in response.text[:12000].lower(),
            "current_response": f"live/{stage}.body",
        }) from exc
    if response.status_code < 200 or response.status_code >= 300:
        raise LiveFailure(stage, "http_error", {"http_status": response.status_code,
                                               "server_status": payload.get("status") if isinstance(payload, dict) else None})
    if not isinstance(payload, dict):
        raise LiveFailure(stage, "unexpected_json_shape")
    return payload


def fare_amount(fare):
    price = fare.get("price") or {}
    raw = price.get("totalAmountWithFraction", price.get("totalAmount"))
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float("inf")


class FlightCatalog:
    def __init__(self):
        self.maps = {name: {} for name in ["trips", "legs", "fares", "providers", "airports", "airlines"]}
        self.server_count = None
        self.search_completed = None

    def add(self, payload):
        for name, mapping in self.maps.items():
            key = "code" if name in {"providers", "airports", "airlines"} else "id"
            for value in payload.get(name) or []:
                if isinstance(value, dict) and value.get(key) is not None:
                    mapping[str(value[key])] = value
        self.server_count = payload.get("count", self.server_count)
        if "searchCompleted" in payload:
            self.search_completed = payload["searchCompleted"]

    def flights(self):
        grouped = {}
        for fare in self.maps["fares"].values():
            grouped.setdefault(str(fare.get("tripId")), []).append(fare)
        flights, missing = [], 0
        for trip_id, fares in grouped.items():
            trip = self.maps["trips"].get(trip_id)
            if not trip or not trip.get("legIds"):
                missing += 1
                continue
            legs = [self.maps["legs"].get(str(i)) for i in trip["legIds"]]
            if any(leg is None for leg in legs):
                missing += 1
                continue
            offers = []
            for fare in sorted(fares, key=fare_amount):
                provider = self.maps["providers"].get(str(fare.get("providerCode")), {})
                offers.append({
                    "fare_id": fare.get("id"), "provider_code": fare.get("providerCode"),
                    "provider_name": provider.get("name"), "price": fare.get("price"),
                    "refundable": fare.get("refundable"), "exchangeable": fare.get("exchangeable"),
                    "remaining_seats": fare.get("remainingSeatsCount"),
                    "payment_fees": fare.get("paymentFees"), "fare_options": fare.get("fareOptions"),
                })
            routes = []
            for leg in legs:
                routes.append({
                    "leg_id": leg.get("id"), "departure_airport": leg.get("departureAirportCode"),
                    "arrival_airport": leg.get("arrivalAirportCode"),
                    "departure": leg.get("departureDateTime"), "arrival": leg.get("arrivalDateTime"),
                    "duration_minutes": leg.get("durationMinutes"), "stops": leg.get("stopoversCount"),
                    "segments": [{
                        "flight_number": seg.get("designatorCode"), "airline": seg.get("airlineCode"),
                        "operating_airline": seg.get("operatingAirlineCode"), "cabin": seg.get("cabin"),
                        "departure_airport": seg.get("departureAirportCode"),
                        "arrival_airport": seg.get("arrivalAirportCode"),
                        "departure": seg.get("departureDateTime"), "arrival": seg.get("arrivalDateTime"),
                        "duration_minutes": seg.get("durationMinutes"), "aircraft": seg.get("aircraftCode"),
                        "transport_type": seg.get("transportType"),
                    } for seg in leg.get("segments") or []],
                })
            if not all(route["segments"] for route in routes):
                missing += 1
                continue
            flights.append({"trip_id": trip_id, "legs": routes, "offers": offers})
        flights.sort(key=lambda f: fare_amount({"price": f["offers"][0]["price"]}))
        return flights, missing


def run(args, report):
    client = LiveHTTP(args.timeout, report["run_id"], args.proxy, args.tls_profile)
    bridge = NodeBridge(client, args)
    url = page_url(args)
    business = BusinessRuntime(client, args, url)
    page_headers = {
        "User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip, deflate, br, zstd",
        "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1", "Upgrade-Insecure-Requests": "1", "Priority": "u=0, i", "TE": "trailers",
    }
    try:
        page = client.request("page", "GET", url, headers=page_headers)
        report["page_status"] = page.status_code
        report["page_classification"] = response_kind(page)
        if report["page_classification"] == "hard_block":
            report["node"] = {"status": "skipped", "reason": "hard_block_without_challenge_bootstrap"}
        elif report["page_classification"] == "challenge" and not args.no_node and not args.probe_only:
            node_result = bridge.start(page)
            report["node"] = {k: node_result[k] for k in ["status", "error", "requests_executed"] if k in node_result}
            if node_result.get("location"):
                location = urljoin(url, node_result["location"])
                if urlparse(location).hostname != "www.wego.com":
                    raise LiveFailure("node", "Node navigation left the Wego origin")
                page = client.request("page", "GET", location, headers=page_headers)
                report["page_status_after_node"] = page.status_code
        if not args.probe_only:
            business.context("bootstrap")
        init = client.request("init", "GET", f"{ORIGIN}/boot/api/init", headers=api_headers(url, init=True))
        report["init_status"] = init.status_code
        report["init_classification"] = response_kind(init)
        if report["init_classification"] == "hard_block":
            raise LiveFailure("init", "hard_block", {
                "http_status": init.status_code,
                "note": "Cloudflare blocked page without a challenge bootstrap. No repeated retries or precursor-based clearance attempt.",
                "current_response": "live/init.body",
            })
        if args.probe_only:
            report.update(status="probe_only", success=False, cookie_names=sorted({c["name"] for c in client.cookies()}))
            return
        init_payload = response_json(init, "init")
        if init_payload.get("success") is not True:
            raise LiveFailure("init", "initialization_not_successful", {"server_status": init_payload.get("status")})
        # /boot/api/init may validly return no data. Original JS retains its current
        # locally initialized client/bucketing state in that case.
        context = business.context("create", init_payload)
        query = urlencode({"clientId": context["clientId"], "currencyCode": "USD", "locale": "zh-hk"})
        create_url = f"{ORIGIN}/api/v3/metasearch/flights/searches?{query}"
        body = json.dumps(search_body(args), ensure_ascii=False, separators=(",", ":"))
        created = response_json(client.request("create", "POST", create_url,
                                headers=api_headers(url, create=True, context=context), body=body), "create")
        search_id = (created.get("search") or {}).get("id")
        if not search_id:
            raise LiveFailure("create", "new_search_id_missing")
        report["search_id"] = search_id
        catalog = FlightCatalog()
        catalog.add(created)
        # offset=0 is the captured initial poll. Stop on usable results; do not invent
        # a final-poll condition or claim that partial supplier results are complete.
        for poll in range(args.max_polls):
            if poll:
                time.sleep(args.poll_interval)
            context = business.context("results")
            query = urlencode({"locale": "zh-hk", "currencyCode": "USD", "clientId": context["clientId"],
                               "offset": 0, "isLastPolling": "false", "include_filters": "false"})
            results_url = f"{ORIGIN}/api/v3/metasearch/flights/searches/{search_id}/results?{query}"
            results = response_json(client.request("results", "GET", results_url,
                                    headers=api_headers(url, context=context)), "results")
            result_search_id = (results.get("search") or {}).get("id")
            if result_search_id is not None and str(result_search_id) != str(search_id):
                raise LiveFailure("results", "response_search_id_mismatch")
            catalog.add(results)
            flights, missing = catalog.flights()
            report.update(polls=poll + 1, search_completed=catalog.search_completed,
                          server_count=catalog.server_count,
                          observed={name: len(items) for name, items in catalog.maps.items()},
                          unjoined_trip_count=missing)
            if flights:
                report.update(status="success", success=True, flight_count=len(flights), flights=flights,
                              note="Current live results; search_completed may be false or unavailable.")
                return
            if catalog.search_completed is True:
                break
        raise LiveFailure("results", "no_usable_flights_in_poll_window", {"polls": report.get("polls")})
    finally:
        report["requests"] = client.events
        report["business_runtime"] = business.events
        bridge.close()
        client.session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="ICT")
    parser.add_argument("--destination", default="CAI")
    parser.add_argument("--outbound", default="2026-12-11")
    parser.add_argument("--inbound", default="2026-12-26")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--bridge-timeout", type=float, default=90)
    parser.add_argument("--node-entry", type=Path, default=ROOT / "code.js")
    parser.add_argument("--max-polls", type=int, default=8)
    parser.add_argument("--poll-interval", type=float, default=2)
    parser.add_argument("--limit", type=int, default=20, help="Console flight limit; JSON artifact contains all received flights")
    parser.add_argument("--probe-only", action="store_true", help="Read current page and init; never create a search")
    parser.add_argument("--no-node", "--skip-challenge", dest="no_node", action="store_true",
                        help="Skip the challenge Node runtime only; current business JS still runs")
    parser.add_argument("--proxy", help="Explicit user-configured HTTP/SOCKS proxy URL; no external proxy is discovered")
    parser.add_argument("--tls-profile", choices=["firefox155"], help="Use the installed Firefox transport profile; UA remains the captured Firefox 161 value")
    args = parser.parse_args()
    args.origin, args.destination = args.origin.upper(), args.destination.upper()
    if args.max_polls < 1 or args.poll_interval < 0 or args.timeout <= 0 or args.bridge_timeout <= 0 or args.limit < 0:
        parser.error("timeouts/polls must be positive and interval/limit nonnegative")
    try:
        out, inbound = dt.date.fromisoformat(args.outbound), dt.date.fromisoformat(args.inbound)
    except ValueError:
        parser.error("dates must be YYYY-MM-DD")
    if out < dt.date.today() or inbound < out:
        parser.error("departure must not be in the past and return must not precede departure")
    LIVE.mkdir(exist_ok=True)
    report = {"run_id": str(uuid.uuid4()), "started_at": utc_now(), "status": "started", "success": False,
              "proxy_configured": bool(args.proxy), "tls_profile": args.tls_profile,
              "input": {"origin": args.origin, "destination": args.destination, "outbound": args.outbound,
                        "inbound": args.inbound, "adults": 1, "cabin": "economy", "currency": "USD", "locale": "zh-hk"}}
    # Replace a prior result before any request, so an unsuccessful run cannot leave
    # an earlier successful flight artifact looking like the current outcome.
    write_json(LIVE / "flight_results.json", report)
    try:
        run(args, report)
    except LiveFailure as exc:
        report.update(status="failed", failure={"stage": exc.stage, "reason": exc.reason, **exc.details})
    except Exception as exc:
        report.update(status="failed", failure={"stage": "client", "reason": type(exc).__name__, "error": str(exc)})
    report["finished_at"] = utc_now()
    write_json(LIVE / "flight_results.json", report)
    shown = {k: v for k, v in report.items() if k not in {"flights", "requests"}}
    if report.get("flights"):
        shown["flights"] = report["flights"][:args.limit]
    shown["artifact"] = str(LIVE / "flight_results.json")
    print(json.dumps(shown, ensure_ascii=False, indent=2))
    return 0 if report["success"] or report["status"] == "probe_only" else 2


if __name__ == "__main__":
    raise SystemExit(main())
