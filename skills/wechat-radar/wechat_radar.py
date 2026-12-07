#!/usr/bin/env python3
"""Follow WeChat Official Accounts (微信公众号): list what they published recently.

Python 3.8+ standard library only. You log in once by scanning a QR code with the WeChat
user that manages any Official Account (a free personal one is enough); the session stays
on this machine in ~/.config/wechat-radar/.

    python3 wechat_radar.py login
    python3 wechat_radar.py add "机器之心" "晚点LatePost"
    python3 wechat_radar.py fetch --hours 24 --text
    python3 wechat_radar.py list | status | search NAME | remove NAME | logout

It only ever contacts mp.weixin.qq.com.
"""
import argparse
import gzip
import http.cookiejar
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE = "https://mp.weixin.qq.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
HOME = Path(os.environ.get("WECHAT_RADAR_HOME") or Path.home() / ".config" / "wechat-radar")
SESSION, ACCOUNTS, STATE = HOME / "session.json", HOME / "accounts.json", HOME / "state.json"
BEIJING = timezone(timedelta(hours=8))
TIMEOUT = 20
EXPIRED_CODES = (200003, 200014, 200040, -1)   # session or token no longer valid
RATE_LIMIT_CODE = 200013                       # "freq control"
BODY_ID = re.compile(r"""\bid\s*=\s*["']?js_content(?=["'\s>])""")
MAX_PAGES = 4                                  # pages of an account's post list to walk, at most


class RadarError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


class NeedLogin(RadarError):
    def __init__(self, why="You're not logged in."):
        super().__init__(f"{why} Run: python3 wechat_radar.py login", 2)


class NotJSON(RadarError):
    pass


class RateLimited(RadarError):
    def __init__(self):
        super().__init__("WeChat is limiting requests from this login (\"freq control\"). "
                         "This usually clears within an hour or two. Don't retry right away.", 4)


# ───────────────────────── local files ─────────────────────────

def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception:
        raise RadarError(f"{path} is damaged. Delete it and set up again.")


def save(path, data):
    """Writes through a private temporary file, so the data is never readable by others, even briefly."""
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, tmp = tempfile.mkstemp(dir=str(HOME), prefix=path.name + ".", suffix=".tmp")   # created 0600
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ───────────────────────── network ─────────────────────────

class SameSiteOnly(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to https://mp.weixin.qq.com, and never when it is told not to follow."""

    def __init__(self, follow):
        self.follow = follow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if not self.follow or parts.scheme != "https" or parts.hostname != "mp.weixin.qq.com":
            return None   # urllib then raises HTTPError for the 3xx answer itself
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def new_opener(follow, jar=None):
    handlers = [SameSiteOnly(follow)]
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    return urllib.request.build_opener(*handlers)


def request(opener, url, params=None, data=None, cookie=None, raw=False, ajax=False):
    """One call to mp.weixin.qq.com. Pass an opener that doesn't follow redirects whenever a cookie is sent."""
    if params:
        url += "?" + urllib.parse.urlencode(params)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "mp.weixin.qq.com":
        raise RadarError("Refusing to contact anything other than https://mp.weixin.qq.com.")
    headers = {"User-Agent": UA, "Referer": BASE + "/"}
    if cookie:
        headers["Cookie"] = cookie
    if ajax:
        headers["X-Requested-With"] = "XMLHttpRequest"
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=body, headers=headers)
            try:
                with opener.open(req, timeout=TIMEOUT) as r:
                    content = r.read(30 * 1024 * 1024)
            except urllib.error.HTTPError as e:
                if not 300 <= e.code < 400:
                    raise
                content = e.read()   # a redirect we chose not to follow: its own body is the answer
                if cookie:
                    raise NeedLogin("WeChat sent the request to its login page: the login has expired.")
            if content[:2] == b"\x1f\x8b":
                content = gzip.decompress(content)
            if raw:
                return content
            try:
                return json.loads(content.decode("utf-8-sig", "replace"))
            except ValueError:
                raise NotJSON("WeChat answered with something unexpected (not JSON). Try again in a minute.")
        except RadarError:
            raise
        except Exception as e:   # only the error's type is shown: its text can contain header values
            last = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else e.__class__.__name__
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise RadarError(f"Couldn't reach WeChat ({last}). Check the network connection and try again.")


def api(session, path, params):
    """A logged-in call to the Official Account admin site. Redirects are never followed with the login cookie."""
    params = dict(params, token=session["token"], lang="zh_CN", f="json", ajax=1)
    try:
        data = request(new_opener(False), f"{BASE}/cgi-bin/{path}", params=params, cookie=session["cookie"], ajax=True)
    except NotJSON:
        raise NeedLogin("WeChat didn't answer like a logged-in session: the login has probably expired.")
    if not isinstance(data, dict):
        raise RadarError("WeChat's answer had an unexpected shape.")
    ret = (data.get("base_resp") or {}).get("ret", 0)
    if ret == RATE_LIMIT_CODE:
        raise RateLimited()
    if ret in EXPIRED_CODES:
        raise NeedLogin("The WeChat login has expired (it lasts a few days).")
    if ret != 0:
        raise RadarError(f"WeChat refused the request (code {ret}).")
    return data


def get_session():
    session = load(SESSION, None)
    if not isinstance(session, dict) or not session.get("token") or not session.get("cookie"):
        raise NeedLogin()
    if not re.fullmatch(r"[\x20-\x7e]+", str(session["cookie"])) or not re.fullmatch(r"\w+", str(session["token"])):
        raise NeedLogin("The saved login is damaged.")
    if time.time() > session.get("expires", 0) - 600:
        raise NeedLogin("The WeChat login has expired (it lasts a few days).")
    return session


# ───────────────────────── login ─────────────────────────

def field(answer, name):
    """WeChat has answered with the field at the top level and inside "data" at different times."""
    if not isinstance(answer, dict):
        return None
    inner = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    return answer.get(name) if answer.get(name) is not None else inner.get(name)


def cmd_login(args):
    jar = http.cookiejar.CookieJar()
    opener, final = new_opener(True, jar), new_opener(False, jar)
    form = {"userlang": "zh_CN", "redirect_url": "", "login_type": "3", "token": "", "lang": "zh_CN"}
    started = request(opener, f"{BASE}/cgi-bin/bizlogin", params={"action": "startlogin"}, data=form)
    uuid = field(started, "uuid") or next((c.value for c in jar if c.name == "uuid"), None)
    if not uuid:
        raise RadarError("WeChat didn't start a login. Try again in a minute.")
    stamp = lambda: str(int(time.time() * 1000))
    png = request(opener, f"{BASE}/cgi-bin/scanloginqrcode",
                  params={"action": "getqrcode", "uuid": uuid, "rd": stamp()}, raw=True)
    if not png:
        raise RadarError("WeChat didn't return a QR code. Try again in a minute.")
    handle, name = tempfile.mkstemp(prefix="wechat-radar-qr-", suffix=".png")
    qr = Path(name)
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(png)
        print(f"QR code saved to: {qr}")
        print("Scan it with WeChat (the user that manages your Official Account), then confirm on the phone.")
        shown = False
        if not args.no_open:
            try:
                shown = bool(webbrowser.open(qr.as_uri()))
            except Exception:
                shown = False
        if not shown:
            print("Open that image file yourself to see the QR code.")
        print(f"Waiting up to {args.timeout} seconds...", flush=True)
        deadline, told = time.time() + args.timeout, False
        while True:
            if time.time() > deadline:
                raise RadarError("Nobody confirmed the QR code in time. Run login again.")
            try:
                asked = request(opener, f"{BASE}/cgi-bin/scanloginqrcode",
                                params={"action": "ask", "uuid": uuid, "rd": stamp()})
            except RadarError:
                time.sleep(2)   # one bad answer while waiting isn't a reason to give up
                continue
            status = field(asked, "status")
            if status == 1:
                break
            if status in (2, 3):
                raise RadarError("The QR code expired or the login was cancelled. Run login again.")
            if status in (4, 6) and not told:
                if field(asked, "acct_size") == 0:
                    raise RadarError("This WeChat user doesn't manage any Official Account. Register a free "
                                     "personal one on the WeChat Official Accounts Platform first.")
                print("Scanned. Confirm the login on the phone...", flush=True)
                told = True
            time.sleep(2)
        done = request(final, f"{BASE}/cgi-bin/bizlogin", params={"action": "login"}, data=dict(form, uuid=uuid))
    finally:
        try:
            qr.unlink()
        except OSError:
            pass
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(str(field(done, "redirect_url") or "")).query)
    token = (query.get("token") or [str(field(done, "token") or "")])[0]
    cookie = "; ".join(f"{c.name}={c.value}" for c in jar)
    if not re.fullmatch(r"\w+", token) or not re.fullmatch(r"[\x20-\x7e]+", cookie):
        raise RadarError("WeChat confirmed the scan but gave no usable session. Run login again.")
    expires = next((c.expires for c in jar if c.name == "slave_sid" and c.expires), None)
    expires = int(expires or time.time() + 72 * 3600)
    save(SESSION, {"token": token, "cookie": cookie, "expires": expires, "saved": int(time.time())})
    print(f"✅ Logged in. The login lasts until about {fmt(expires)}.")


def cmd_logout(args):
    for path in (SESSION,):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    print("Logged out: the saved WeChat session was deleted from this machine.")


def cmd_status(args):
    session, accounts, state = load(SESSION, None), load(ACCOUNTS, []), load(STATE, {})
    if not session:
        print("Login: not logged in. Run: python3 wechat_radar.py login")
    elif time.time() > session.get("expires", 0) - 600:
        print("Login: expired. Run: python3 wechat_radar.py login")
    else:
        print(f"Login: OK until about {fmt(session['expires'])}")
    print(f"Watchlist: {len(accounts)} account(s)")
    print("Last fetch: " + (fmt(state["last_fetch"]) if state.get("last_fetch") else "never"))
    print(f"Files: {HOME}")


# ───────────────────────── watchlist ─────────────────────────

def search(session, name):
    data = api(session, "searchbiz", {"action": "search_biz", "query": name, "count": 5, "begin": 0})
    found = data.get("list") if isinstance(data.get("list"), list) else []
    return [{"name": str(i.get("nickname") or ""), "fakeid": str(i["fakeid"]), "wechat_id": str(i.get("alias") or ""),
             "about": " ".join(str(i.get("signature") or "").split())[:60]}
            for i in found if isinstance(i, dict) and i.get("fakeid") and i.get("nickname")]


def show_matches(matches):
    for n, m in enumerate(matches, 1):
        print(f"  {n}. {m['name']}" + (f"  (WeChat ID: {m['wechat_id']})" if m["wechat_id"] else "")
              + (f"  — {m['about']}" if m["about"] else ""))


def cmd_search(args):
    matches = search(get_session(), args.name)
    if not matches:
        print(f"No Official Account found for \"{args.name}\".")
        return
    print(f"Accounts matching \"{args.name}\":")
    show_matches(matches)


def cmd_add(args):
    if args.pick and len(args.names) != 1:
        raise RadarError("--pick works with one name at a time.")
    session, accounts, unclear = get_session(), load(ACCOUNTS, []), 0
    for n, name in enumerate(args.names):
        if any(a["name"] == name for a in accounts):
            print(f"• {name}: already on the watchlist")
            continue
        if n:
            time.sleep(args.interval)
        matches = search(session, name)
        exact = [m for m in matches if m["name"] == name]
        if args.pick:
            if not 1 <= args.pick <= len(matches):
                raise RadarError(f"--pick {args.pick}: there are only {len(matches)} matches.")
            chosen = matches[args.pick - 1]
        elif len(exact) == 1 or (not exact and len(matches) == 1):
            chosen = (exact or matches)[0]
        else:
            unclear += 1
            if matches:
                print(f"? {name}: several accounts match. Add the right one with --pick N:")
                show_matches(matches)
            else:
                print(f"✗ {name}: no Official Account found with this name")
            continue
        if any(a["fakeid"] == chosen["fakeid"] for a in accounts):
            print(f"• {chosen['name']}: already on the watchlist")
            continue
        accounts.append({"name": chosen["name"], "fakeid": chosen["fakeid"], "wechat_id": chosen["wechat_id"]})
        save(ACCOUNTS, accounts)
        print(f"✓ {chosen['name']}: added" + ("" if chosen["name"] == name else f" (you asked for \"{name}\")"))
    print(f"Watchlist: {len(accounts)} account(s)")
    if unclear:
        sys.exit(3)


def cmd_remove(args):
    accounts = load(ACCOUNTS, [])
    kept = [a for a in accounts if a["name"] not in args.names]
    for name in args.names:
        print(f"{'✓ removed' if any(a['name'] == name for a in accounts) else '✗ not on the watchlist'}: {name}")
    save(ACCOUNTS, kept)
    print(f"Watchlist: {len(kept)} account(s)")


def cmd_list(args):
    accounts = load(ACCOUNTS, [])
    if not accounts:
        print("The watchlist is empty. Add accounts with: python3 wechat_radar.py add \"NAME\"")
    for a in accounts:
        print(f"- {a['name']}" + (f"  (WeChat ID: {a['wechat_id']})" if a.get("wechat_id") else ""))


# ───────────────────────── fetch ─────────────────────────

def fmt(ts):
    return datetime.fromtimestamp(int(ts), BEIJING).strftime("%Y-%m-%d %H:%M")


def parse_time(raw):
    """Unix seconds, as a number or digits; or a date string, read as Beijing time when it has no zone."""
    if isinstance(raw, (int, float)) and raw > 0:
        return int(raw)
    if isinstance(raw, str):
        raw = raw.strip()
        if re.fullmatch(r"\d{9,11}", raw):
            return int(raw)
        for pattern in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M"):
            try:
                moment = datetime.strptime(raw, pattern)
                if pattern.endswith("Z"):
                    moment = moment.replace(tzinfo=timezone.utc)
                return int((moment if moment.tzinfo else moment.replace(tzinfo=BEIJING)).timestamp())
            except ValueError:
                continue
    return None


def recent_posts(session, account, cutoff, interval):
    """Every post of this account since the cutoff, newest first. Walks further pages while they are still recent."""
    posts, seen, begin, unreadable = [], set(), 0, 0
    for page_number in range(MAX_PAGES):
        if page_number:
            time.sleep(interval)
        data = api(session, "appmsgpublish", {"sub": "list", "sub_action": "list_ex", "fakeid": account["fakeid"],
                                              "begin": begin, "count": 20})
        try:
            page = json.loads(data.get("publish_page") or "{}")
            items = page.get("publish_list") or []
            if not isinstance(items, list):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise RadarError("WeChat's answer had an unexpected shape.")
        oldest = None
        for item in items:
            try:
                arts = json.loads(item.get("publish_info") or "{}").get("appmsgex") or []
            except (ValueError, TypeError, AttributeError):
                unreadable += 1
                continue
            for art in arts:
                created = parse_time(art.get("create_time")) or parse_time(art.get("update_time")) \
                    if isinstance(art, dict) else None
                link = art.get("link") if isinstance(art, dict) else None
                if not created or not isinstance(link, str) or not link:
                    unreadable += 1
                    continue
                oldest = created if oldest is None else min(oldest, created)
                link = link.replace("http://", "https://", 1)
                if created >= cutoff and link not in seen:
                    seen.add(link)
                    posts.append({"account": account["name"], "title": " ".join(str(art.get("title") or "").split()),
                                  "link": link, "published": fmt(created), "timestamp": created,
                                  "summary": " ".join(str(art.get("digest") or "").split())})
        if not items or oldest is None or oldest < cutoff:
            break
        begin += len(items)
    else:
        unreadable += 1   # still inside the window after the last page: older posts may be missing
    posts.sort(key=lambda p: -p["timestamp"])
    return posts, unreadable


class TextOnly(HTMLParser):
    """Plain text of the article body (id="js_content"), enough to judge and summarize it."""
    BREAKS = {"p", "div", "section", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root, self.depth, self.skip, self.done, self.parts = None, 0, 0, False, []

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        if self.root is None:
            if dict(attrs).get("id") == "js_content":
                self.root, self.depth = tag, 1
            return
        if tag == self.root:
            self.depth += 1
        if tag in ("script", "style"):
            self.skip += 1
        if tag in self.BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.done or self.root is None:
            return
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        if tag in self.BREAKS:
            self.parts.append("\n")
        if tag == self.root:
            self.depth -= 1
            self.done = self.depth == 0

    def handle_data(self, data):
        if self.root is not None and not self.done and not self.skip:
            self.parts.append(data)


def article_text(link, limit):
    """Reads the public article page. No login cookie is sent for this."""
    page = request(new_opener(True), link, raw=True).decode("utf-8-sig", "replace")
    marker = BODY_ID.search(page)
    if "wappoc_appmsgcaptcha" in page or not marker:
        return None
    parser = TextOnly()
    parser.feed(page[page.rfind("<", 0, marker.start()):])
    lines = [" ".join(l.split()) for l in "".join(parser.parts).replace("\xa0", " ").split("\n")]
    text = "\n".join(l for l in lines if l)
    if not text:
        return None
    return text if not limit or len(text) <= limit else text[:limit].rstrip() + " …[cut]"


def cmd_fetch(args):
    session, accounts, state = get_session(), load(ACCOUNTS, []), load(STATE, {})
    if not accounts:
        raise RadarError("The watchlist is empty. Add accounts first: python3 wechat_radar.py add \"NAME\"")
    if args.only:
        wanted = [n.strip() for n in args.only.split(",") if n.strip()]
        missing = [n for n in wanted if not any(a["name"] == n for a in accounts)]
        if missing:
            raise RadarError("Not on the watchlist: " + ", ".join(missing))
        accounts = [a for a in accounts if a["name"] in wanted]
    started = int(time.time())
    last = state.get("last_fetch") if isinstance(state.get("last_fetch"), int) else None
    if args.since_last and last:
        cutoff = max(last, started - 7 * 86400)
    else:
        cutoff = started - int(args.hours * 3600)
    posts, problems, stopped, tried, succeeded = [], [], None, 0, 0
    for n, account in enumerate(accounts):
        if n:
            time.sleep(args.interval)
        print(f"[{n + 1}/{len(accounts)}] {account['name']}", file=sys.stderr, flush=True)
        tried += 1
        try:
            found, unreadable = recent_posts(session, account, cutoff, args.interval)
        except RateLimited as e:
            tried -= 1
            stopped = f"Stopped after {n} of {len(accounts)} accounts: {e}"
            break
        except NeedLogin:
            raise
        except RadarError as e:
            problems.append(f"{account['name']}: {e}")
            continue
        succeeded += 1
        if unreadable:
            problems.append(f"{account['name']}: some posts couldn't be read from WeChat's answer and may be missing")
        if len(found) > args.per_account:
            problems.append(f"{account['name']}: {len(found) - args.per_account} more post(s) in this period are "
                            f"not shown (raise --per-account to see them)")
        posts += found[:args.per_account]
    if args.text:
        for n, post in enumerate(posts):
            if n:
                time.sleep(1.2)
            try:
                post["text"] = article_text(post["link"], args.max_chars)
            except RadarError:
                post["text"] = None
            if post["text"] is None:
                post["text_note"] = "couldn't read the full text; judge from the title and summary"
    window = f"since {fmt(cutoff)} (Beijing time)"
    complete = not stopped and succeeded == len(accounts)
    if args.json:
        print(json.dumps({"window": window, "accounts_planned": len(accounts), "accounts_checked": succeeded,
                          "complete": complete, "posts": posts, "problems": problems, "stopped": stopped},
                         ensure_ascii=False, indent=2))
    else:
        print(f"# {len(posts)} new post(s) from {succeeded} of {len(accounts)} account(s), {window}\n")
        for n, p in enumerate(posts, 1):
            print(f"## {n}. {p['title']}\n- Account: {p['account']}\n- Published: {p['published']}\n- Link: {p['link']}")
            if p["summary"]:
                print(f"- Summary: {p['summary']}")
            if "text" in p:
                print("\n" + (p["text"] or f"({p['text_note']})"))
            print()
        for line in problems:
            print(f"⚠️  {line}")
        if stopped:
            print(f"⚠️  {stopped}")
        if not complete:
            print("⚠️  Not every account was checked, so --since-last will cover this period again next time.")
    sys.stdout.flush()
    # the "since last time" mark only moves once every account was checked and the result was handed over
    if complete and not args.only:
        save(STATE, dict(state, last_fetch=started))
    if stopped and not posts:
        sys.exit(4)
    if succeeded == 0:
        sys.exit(1)


def main():
    p = argparse.ArgumentParser(description="Follow WeChat Official Accounts: list what they published recently.")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("login", help="log in by scanning a QR code with WeChat")
    s.add_argument("--timeout", type=int, default=170, help="seconds to wait for the scan (default 170)")
    s.add_argument("--no-open", action="store_true", help="don't open the QR image automatically")
    s.set_defaults(run=cmd_login)
    sub.add_parser("logout", help="delete the saved login").set_defaults(run=cmd_logout)
    sub.add_parser("status", help="show login state and watchlist size").set_defaults(run=cmd_status)
    s = sub.add_parser("search", help="look up an Official Account by name")
    s.add_argument("name")
    s.set_defaults(run=cmd_search)
    s = sub.add_parser("add", help="add accounts to the watchlist")
    s.add_argument("names", nargs="+", metavar="NAME")
    s.add_argument("--pick", type=int, metavar="N", help="when several accounts match, take the Nth")
    s.add_argument("--interval", type=float, default=3.0, help=argparse.SUPPRESS)
    s.set_defaults(run=cmd_add)
    s = sub.add_parser("remove", help="remove accounts from the watchlist")
    s.add_argument("names", nargs="+", metavar="NAME")
    s.set_defaults(run=cmd_remove)
    sub.add_parser("list", help="show the watchlist").set_defaults(run=cmd_list)
    s = sub.add_parser("fetch", help="list recent posts of the accounts on the watchlist")
    s.add_argument("--hours", type=float, default=24, help="look back this many hours (default 24)")
    s.add_argument("--since-last", action="store_true", help="everything since the previous full fetch (max 7 days)")
    s.add_argument("--only", metavar="NAMES", help="only these accounts, comma-separated")
    s.add_argument("--text", action="store_true", help="include the article text, to judge and summarize")
    s.add_argument("--max-chars", type=int, default=3000, help="cut each article text (default 3000; 0 = all)")
    s.add_argument("--per-account", type=int, default=20, help="show at most this many posts per account (default 20)")
    s.add_argument("--interval", type=float, default=2.0, help="seconds between accounts (default 2, minimum 1)")
    s.add_argument("--json", action="store_true", help="JSON output")
    s.set_defaults(run=cmd_fetch)
    args = p.parse_args()
    if args.command == "fetch":
        if not 0 < args.hours <= 168:
            p.error("--hours must be between 0 and 168 (7 days)")
        if args.interval < 1 or args.max_chars < 0 or args.per_account < 1:
            p.error("--interval and --per-account must be at least 1; --max-chars can't be negative")
    if args.command == "login" and not 30 <= args.timeout <= 600:
        p.error("--timeout must be between 30 and 600 seconds")
    try:
        args.run(args)
    except RadarError as e:
        print(f"❌ {e}", file=sys.stderr)
        sys.exit(e.code)
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        sys.exit(130)
    except Exception as e:   # never show a traceback to the user
        print(f"❌ Unexpected problem ({e.__class__.__name__}: {e}).", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
