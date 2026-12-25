#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
羊毛雷达 woolradar — 五类福利监控 / 去重 / 整点汇总 / 日报 / 面板

命令:
  python3 wool.py check        抓一轮所有源，入库（不推送）
  python3 wool.py routine      定时入口: check → 整点限量汇总 / 8:00 日报 → 刷新面板
  python3 wool.py hourly       立刻生成整点限量汇总（不自动推送）
  python3 wool.py daily        立刻生成今日羊毛日报（不自动推送）
  python3 wool.py dashboard    重新生成 data/dashboard.html
  python3 wool.py list [-n 30] 列出最近入库
  python3 wool.py status       信息源状态 / 今日概览
"""
import argparse
import base64
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DATA.mkdir(parents=True, exist_ok=True)
DB = DATA / "wool.db"
CFG = ROOT / "config.json"
DASH = DATA / "dashboard.html"
PHONE_DASH_DIR = Path("/sdcard/Download/DSH-Go/woolradar")
UA = ("Mozilla/5.0 (Linux; Android 14; WeaveWoolRadar/1.0) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")
WEEK = "一二三四五六日"


def now():
    # 统一按北京时间（GitHub Actions 默认 UTC）
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(os.environ.get("WOOL_TZ", "Asia/Shanghai"))).replace(tzinfo=None)
    except Exception:
        return datetime.utcnow() + timedelta(hours=8)


def ts():
    return int(time.time())


def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS items (
        id TEXT PRIMARY KEY, urlkey TEXT, src TEXT, title TEXT, summary TEXT, url TEXT,
        cat TEXT, cat_raw TEXT, price REAL, deadline TEXT, cond TEXT, cost TEXT,
        urgent INTEGER DEFAULT 0, score INTEGER DEFAULT 50, tags TEXT,
        first_seen INTEGER, last_seen INTEGER, pushed_hourly TEXT, pushed_daily TEXT
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS srcs (
        name TEXT PRIMARY KEY, last_ok INTEGER, last_err TEXT, last_err_at INTEGER,
        last_count INTEGER DEFAULT 0, ok_count INTEGER DEFAULT 0, fail_count INTEGER DEFAULT 0
    )""")
    con.execute("CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT)")
    con.execute("""CREATE TABLE IF NOT EXISTS digests (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, stamp TEXT, body TEXT, created_at INTEGER
    )""")
    con.commit()
    return con


# ---------------------------------------------------------------- 分类

CATS = [
    ("ai", "① AI 限免 / API / Token", [
        "ai", "gpt", "chatgpt", "claude", "gemini", "openrouter", "api", "token", "额度",
        "大模型", "llm", "deepseek", "qwen", "kimi", "豆包", "通义", "文心", "copilot",
        "cursor", "midjourney", "sora", "perplexity", "grok", "代码助手", "模型",
    ]),
    ("cloud", "② 免费 VPS / 域名 / 云服务器", [
        "vps", "服务器", "云主机", "云服务器", "域名", "cdn", "云厂商", "aws", "azure",
        "gcp", "oracle", "cloudflare", "对象存储", "oss", "容器", "kubernetes", "hosting",
        "免费主机", "虚拟主机", "docker", "ipv6", "隧道", "组网",
    ]),
    ("telco", "③ 话费 / 流量 / 银行立减金", [
        "话费", "流量", "立减金", "银行", "信用卡", "中国移动", "中国联通", "中国电信",
        "云闪付", "翼支付", "手机充值", "充话费", "加油", "打车", "乘车", "公交",
    ]),
    ("software", "⑤ 软件限免 / 游戏 / 兑换码", [
        "限免", "兑换码", "激活码", "steam", "epic", "游戏", "会员", "app store", "软件",
        "影视", "音乐", "白嫖", "免费领", "领会员", "vip", "序章", "dlc",
    ]),
    ("shopping", "④ 购物神价 / 优惠券 / 降价", [
        "券", "神价", "好价", "优惠", "降价", "满减", "包邮", "天猫", "京东", "淘宝",
        "拼多多", "抖音", "美团", "饿了么", "外卖", "秒杀", "值得买", "底价", "百亿补贴",
    ]),
]
CAT_ORDER = [c[0] for c in CATS]
CAT_LABEL = {c[0]: c[1] for c in CATS}
CAT_SHORT = {"ai": "AI", "cloud": "云资源", "telco": "话费银行", "shopping": "购物", "software": "软件游戏"}

EXCLUDE_RE = re.compile(r"(已结束|已过期|已失效|已抢光|已抢完|已领完|领完了|活动结束|已下架|已停止)")
URGENT_RE = re.compile(r"(限量|限时|名额|先到先得|秒杀|倒计时|仅剩|抢完即止|前\s*\d+\s*名|前\s*\d+\s*位|"
                       r"\d+\s*小时|今天|今日|今晚|当天|有效期至|截止)")
LOTTERY_RE = re.compile(r"(抽奖|开奖|抽\s*\d+\s*位|随机抽)")
PAID_RE = re.compile(r"(充值|消费|下单|购买|实付|满\s*\d+|邀请|拉新|助力|返现|绑卡|信用卡)")
FREE_RE = re.compile(r"(免费|白嫖|0\s*元|免单|无需付费|零成本|免登录)")
DEADLINE_YMD = re.compile(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})")
DEADLINE_MD = re.compile(r"(?<!\d)(\d{1,2})月(\d{1,2})[日号]")

# 线报酷搜索词（覆盖五类）
XB_SEARCH = [
    "AI 免费", "免费 API", "免费 token", "免费 VPS", "免费服务器", "免费域名",
    "话费", "立减金", "流量", "优惠券", "神价", "限免", "兑换码", "Steam", "Epic 游戏",
]


def classify(title, summary=""):
    text = (title + " " + summary).lower()
    for key, _label, kws in CATS:
        if any(k in text for k in kws):
            return key
    return ""


def extract_deadline(text):
    cur = now()
    cands = []
    for m in DEADLINE_YMD.finditer(text):
        try:
            cands.append(datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            pass
    for m in DEADLINE_MD.finditer(text):
        try:
            cands.append(datetime(cur.year, int(m.group(1)), int(m.group(2))))
        except ValueError:
            pass
    for c in sorted(cands):
        if cur - timedelta(days=1) <= c <= cur + timedelta(days=90):
            return c.strftime("%Y-%m-%d")
    return ""


def score_item(text, urgent, deadline):
    s = 50
    if FREE_RE.search(text):
        s += 12
    if urgent:
        s += 8
    if deadline:
        s += 6
        try:
            d = datetime.strptime(deadline, "%Y-%m-%d")
            if (d - now()).days <= 2:
                s += 6
        except ValueError:
            pass
    if LOTTERY_RE.search(text):
        s -= 18
    if PAID_RE.search(text):
        s -= 10
    return s


def fmt_item(it, idx=None):
    """一条福利的展示（活动内容/领取条件/截止时间/入口/潜在费用）。"""
    num = f"{idx}. " if idx is not None else "• "
    title = it["title"] or "(无标题)"
    summary = (it["summary"] or "").strip().replace("\n", " ")
    if len(summary) > 140:
        summary = summary[:140] + "…"
    cat = CAT_SHORT.get(it["cat"], it["cat"] or "其它")
    lines = [f"{num}【{cat}】{title}"]
    if summary:
        lines.append(f"   内容: {summary}")
    lines.append(f"   条件: {it['cond'] or '见原文（是否要登录/绑卡/实名自行确认）'}")
    lines.append(f"   截止: {it['deadline'] or '未注明（看原文）'}")
    lines.append(f"   入口: {it['url']}")
    lines.append(f"   费用: {it['cost'] or '见原文'}")
    return "\n".join(lines)


def guess_cond_cost(text):
    cond = []
    if re.search(r"绑卡|银行卡", text):
        cond.append("需绑卡")
    if re.search(r"实名", text):
        cond.append("需实名")
    if re.search(r"邀请|助力|拉新", text):
        cond.append("需邀请好友")
    if re.search(r"登录|注册", text):
        cond.append("需登录")
    if re.search(r"支付|下单|购买|实付", text):
        cond.append("可能需支付")
    cost = ""
    if re.search(r"免费|白嫖|(?<!\d)0\s*元|免单", text):
        cost = "免费"
    elif re.search(r"(立减|满\s*\d+\s*减|\d+(\.\d+)?\s*元)", text):
        cost = "见原文金额"
    else:
        cost = "见原文"
    return "，".join(cond), cost


# ---------------------------------------------------------------- HTTP

def http_get(url, timeout=20, headers=None):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "zh-CN,zh;q=0.9"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url, timeout=20):
    return json.loads(http_get(url, timeout=timeout).decode("utf-8", "ignore"))



# ---------------------------------------------------------------- 推送 (WxPusher)

WXPUSHER_URL = "https://wxpusher.zjiecode.com/api/send/message"


def load_config():
    env_j = os.environ.get("WXPUSHER_JSON", "").strip()
    if env_j:
        try:
            return {"wxpusher": json.loads(env_j)}
        except Exception:
            pass
    try:
        return json.loads(CFG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def wxpusher_send(title, content):
    """发一条 WxPusher 通知。返回 (ok, info)。凭据读 config.json / 环境变量。"""
    cfg = (load_config().get("wxpusher") or {})
    if cfg.get("enabled") is False:
        return False, "disabled"
    app = (cfg.get("appToken") or os.environ.get("WXPUSHER_APP_TOKEN") or "").strip()
    uids = cfg.get("uids") or []
    if isinstance(uids, str):
        uids = [uids]
    uids = [u for u in uids if u] or [u for u in [os.environ.get("WXPUSHER_UID", "")] if u]
    topics = cfg.get("topicIds") or []
    if isinstance(topics, (str, int)):
        topics = [topics]
    if app and (uids or topics):
        payload = {"appToken": app, "content": content,
                   "contentType": int(cfg.get("contentType", 1))}
        if title:
            payload["summary"] = title[:100]
        if uids:
            payload["uids"] = uids
        if topics:
            payload["topicIds"] = [int(t) if str(t).isdigit() else t for t in topics]
        if cfg.get("url"):
            payload["url"] = cfg["url"]
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(WXPUSHER_URL, data=data,
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "WoolRadar/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                j = json.loads(r.read().decode("utf-8", "ignore"))
            if j.get("code") != 1000 or j.get("success") is False:
                return False, (j.get("msg") or str(j)[:200])
            for d in (j.get("data") or []):
                if isinstance(d, dict) and d.get("code") not in (None, 1000):
                    return False, (d.get("status") or str(d)[:200])
            return True, j.get("msg") or "处理成功"
        except Exception as e:  # noqa
            return False, f"{type(e).__name__}: {e}"
    spt = (cfg.get("spt") or os.environ.get("WXPUSHER_SPT") or "").strip()
    if spt:
        url = (f"https://wxpusher.zjiecode.com/api/send/message/{spt}/"
               f"{urllib.parse.quote(content)}")
        try:
            raw = http_get(url, timeout=20)
            j = json.loads(raw.decode("utf-8", "ignore"))
            ok = (j.get("code") == 1000)
            return ok, j.get("msg") or str(j)[:200]
        except Exception as e:  # noqa
            return False, f"{type(e).__name__}: {e}"
    return False, "not configured (config.json wxpusher.appToken + uids / topicIds 或 spt)"


# ---------------------------------------------------------------- 源

XBW_BASE = "https://new.xianbao.fun"


def _xbw_items(resp):
    out = []
    if not isinstance(resp, dict):
        return out
    d = resp.get("data") or {}
    for it in (d.get("items") or []):
        if not isinstance(it, dict):
            continue
        title = (it.get("title") or "").strip()
        if not title:
            continue
        url = it.get("url") or ""
        if not url and it.get("id"):
            url = f"{XBW_BASE}/{it.get('id')}.html"
        catname = ""
        c = it.get("category")
        if isinstance(c, dict):
            catname = c.get("name") or ""
        out.append({
            "src": "线报酷", "title": title,
            "summary": (it.get("content") or "").strip(),
            "url": url, "price": it.get("price"),
            "published_at": it.get("published_at"),
            "cat_raw": catname,
        })
    return out


def fetch_xianbaoku():
    calls = [(f"{XBW_BASE}/api/v1/feed?limit=50", None)]
    calls.append((f"{XBW_BASE}/api/v1/shenghuo?limit=30", None))
    for kw in XB_SEARCH:
        calls.append((f"{XBW_BASE}/api/v1/search?q={urllib.parse.quote(kw)}&limit=15", None))
    out, errs = [], []
    for url, _ in calls:
        try:
            j = get_json(url, timeout=20)
            if url.endswith("/shenghuo?limit=30") or "/shenghuo" in url:
                d = j.get("data") or {}
                for it in (d.get("items") or []):
                    nm = (it.get("act_name") or "").strip()
                    if not nm:
                        continue
                    out.append({"src": "线报酷·生活优惠", "title": nm,
                                "summary": it.get("desc") or "",
                                "url": it.get("h5") or "", "price": None,
                                "published_at": None, "cat_raw": it.get("cate_name") or ""})
            else:
                out.extend(_xbw_items(j))
        except Exception as e:  # noqa
            errs.append(f"{url[:60]} {e}")
        time.sleep(0.15)
    if not out and errs:
        raise RuntimeError("线报酷全部失败: " + errs[0])
    return out


def fetch_openrouter():
    """免费模型：pricing prompt/completion 都是 '0'（有 request 定价的也算收费）。"""
    j = get_json("https://openrouter.ai/api/v1/models", timeout=30)
    free = []
    for m in j.get("data") or []:
        p = m.get("pricing") or {}
        pr = str(p.get("prompt", "0"))
        co = str(p.get("completion", "0"))
        rq = str(p.get("request", "0") or "0")
        if pr in ("0", "0.0") and co in ("0", "0.0") and rq in ("0", "0.0"):
            free.append((m.get("id") or "", m.get("name") or m.get("id") or ""))
    return free  # (id, name) — 与上次快照比


def fetch_epic():
    j = get_json("https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions", timeout=25)
    els = (((j.get("data") or {}).get("Catalog") or {}).get("searchStore") or {}).get("elements") or []
    cur = datetime.now(timezone.utc).replace(tzinfo=None)
    out = []
    for e in els:
        title = (e.get("title") or "").strip()
        if not title:
            continue
        promos = ((e.get("promotions") or {}).get("promotionalOffers") or [])
        for grp in promos:
            for o in grp.get("promotionalOffers") or []:
                try:
                    s = datetime.strptime(o.get("startDate", "")[:19], "%Y-%m-%dT%H:%M:%S")
                    en = datetime.strptime(o.get("endDate", "")[:19], "%Y-%m-%dT%H:%M:%S")
                except ValueError:
                    continue
                if s <= cur <= en:
                    slug = e.get("productSlug") or e.get("urlSlug") or ""
                    url = f"https://store.epicgames.com/zh-CN/p/{slug}" if slug else "https://store.epicgames.com/zh-CN/free-games"
                    out.append({
                        "src": "Epic 免费游戏", "title": f"Epic 限免: {title}",
                        "summary": (e.get("description") or "")[:300],
                        "url": url, "price": None,
                        "published_at": None, "cat_raw": "Epic",
                        "deadline": en.strftime("%Y-%m-%d"),
                    })
    return out


def fetch_freefordev():
    """free-for.dev 列表新增条目（GitHub README 基线对比）。"""
    b64 = get_json("https://api.github.com/repos/ripienaar/free-for-dev/readme", timeout=30)
    content = base64.b64decode(b64.get("content") or "").decode("utf-8", "ignore")
    entries = []
    for line in content.splitlines():
        m = re.match(r"\s*[-*]\s*\[([^\]]+)\]\((https?://[^)]+)\)", line)
        if m:
            entries.append((m.group(1).strip(), m.group(2).strip()))
    return entries


def fetch_iqnew():
    raw = http_get("https://www.iqnew.com/activity/", timeout=20,
                   headers={"Referer": "https://www.iqnew.com/"})
    h = None
    for enc in ("gbk", "gb18030", "utf-8"):
        try:
            h = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if h is None:
        h = raw.decode("gbk", "ignore")
    out = []
    for blk in re.findall(r'<li>\s*<a href="(/[^"]+?\.html)"(.*?)</a>\s*</li>', h, re.S):
        href, rest = blk
        mt = re.search(r'title="([^"]*)"', rest)
        title = html.unescape(mt.group(1)).strip() if mt else ""
        if not title:
            title = html.unescape(re.sub(r"<[^>]+>", "", rest)).strip()
            title = re.sub(r"^\d{4}-\d{2}-\d{2}\s*", "", title).strip()
        if not href.startswith(("/activity/", "/mall/", "/news/", "/old/")):
            continue
        out.append({"src": "爱Q生活网", "title": title, "summary": "",
                    "url": "https://www.iqnew.com" + href, "price": None,
                    "published_at": None, "cat_raw": "iqnew"})
    return out


# ---------------------------------------------------------------- 入库

def urlkey_of(url):
    if not url:
        return ""
    try:
        u = urllib.parse.urlsplit(url)
        return (u.netloc + u.path).rstrip("/").lower()
    except Exception:
        return url


def norm_title(t):
    return re.sub(r"[\s\W_]+", "", t.lower())


def item_id(title, url):
    h = hashlib.sha1((norm_title(title) + "|" + urlkey_of(url)).encode("utf-8")).hexdigest()
    return h[:16]


def store_items(con, raw_items):
    """把一批 raw 项入库；返回新增条数。"""
    added = 0
    cur = con.cursor()
    for it in raw_items:
        title = (it.get("title") or "").strip()
        if not title:
            continue
        text = title + " " + (it.get("summary") or "")
        if EXCLUDE_RE.search(text):
            continue
        cat = classify(title, it.get("summary") or "")
        if not cat:
            continue
        deadline = it.get("deadline") or extract_deadline(text)
        if deadline:
            try:
                if datetime.strptime(deadline, "%Y-%m-%d") < now() - timedelta(days=1):
                    continue
            except ValueError:
                pass
        urgent = 1 if URGENT_RE.search(title + it.get("summary", "")) else 0
        cond, cost = guess_cond_cost(text)
        sc = score_item(text, urgent, deadline)
        if sc < 25:
            continue
        iid = item_id(title, it.get("url", ""))
        ukey = urlkey_of(it.get("url", ""))
        row = cur.execute("SELECT id, last_seen FROM items WHERE id=? OR (urlkey=? AND urlkey!='')", (iid, ukey)).fetchone()
        if row:
            cur.execute("UPDATE items SET last_seen=? WHERE id=?", (ts(), row["id"]))
            continue
        cur.execute("""INSERT INTO items(id,urlkey,src,title,summary,url,cat,cat_raw,price,deadline,cond,cost,urgent,score,tags,first_seen,last_seen)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (iid, ukey, it.get("src", ""), title, (it.get("summary") or "")[:400],
                     it.get("url", ""), cat, it.get("cat_raw", ""), it.get("price"),
                     deadline or "", cond, cost, urgent, sc, "", ts(), ts()))
        added += 1
    con.commit()
    return added


def set_src(con, name, ok, count=0, err=""):
    r = con.execute("SELECT * FROM srcs WHERE name=?", (name,)).fetchone()
    if not r:
        con.execute("INSERT INTO srcs(name) VALUES(?)", (name,))
    if ok:
        con.execute("UPDATE srcs SET last_ok=?, last_count=?, ok_count=ok_count+1 WHERE name=?",
                    (ts(), count, name))
    else:
        con.execute("UPDATE srcs SET last_err=?, last_err_at=?, fail_count=fail_count+1 WHERE name=?",
                    (err[:300], ts(), name))
    con.commit()


def state_get(con, k, default=None):
    r = con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def state_set(con, k, v):
    con.execute("INSERT INTO state(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))
    con.commit()


def check(con):
    """并发抓所有源 → 入库；返回各源结果。"""
    results = {}

    def run(name, fn):
        try:
            v = fn()
            return name, True, v, ""
        except Exception as e:  # noqa
            return name, False, None, f"{type(e).__name__}: {e}"

    jobs = [
        ("线报酷", fetch_xianbaoku),
        ("Epic 免费游戏", fetch_epic),
        ("爱Q生活网", fetch_iqnew),
        ("free-for.dev", fetch_freefordev),
    ]
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(run, n, f) for n, f in jobs]
        for fu in futs:
            name, ok, v, err = fu.result()
            if not ok:
                set_src(con, name, False, err=err)
                results[name] = ("ERR", err)
                continue
            if name == "free-for.dev":
                prev = state_get(con, "ffd_keys", "")
                prevset = set(prev.split("\n")) if prev else None
                keys = {f"{a}|{b}" for a, b in v}
                new = [k for k in keys if prevset is None or k not in prevset]
                if prevset is not None and new:
                    raw = [{"src": "free-for.dev", "title": "free-for.dev 新增免费资源: " + k.split("|")[0],
                            "summary": "free-for.dev 免费开发者资源列表新增条目", "url": k.split("|", 1)[1],
                            "price": None, "published_at": None, "cat_raw": ""} for k in new[:20]]
                    added = store_items(con, raw)
                    results[name] = ("OK", len(new), f"新增 {added}")
                else:
                    results[name] = ("OK", len(keys), "基线/无新增")
                state_set(con, "ffd_keys", "\n".join(sorted(keys)))
                set_src(con, name, True, len(keys))
            elif name == "Epic 免费游戏":
                added = store_items(con, v)
                results[name] = ("OK", len(v), f"新增 {added}")
                set_src(con, name, True, len(v))
            else:
                added = store_items(con, v)
                results[name] = ("OK", len(v), f"新增 {added}")
                set_src(con, name, True, len(v))

    # OpenRouter free snapshot
    try:
        free = fetch_openrouter()
        ids = sorted(i for i, _ in free)
        prev = state_get(con, "openrouter_free", "")
        prevset = set(prev.split("\n")) if prev else None
        new = [(i, n) for i, n in free if prevset is not None and i not in prevset]
        raw = [{"src": "OpenRouter", "title": f"OpenRouter 免费模型: {n} ({i})",
                "summary": "OpenRouter 新增可免费调用的模型（pricing=0）",
                "url": f"https://openrouter.ai/{i}", "price": None,
                "published_at": None, "cat_raw": "OpenRouter"} for i, n in (new if prevset is not None else [])]
        added = store_items(con, raw) if raw else 0
        state_set(con, "openrouter_free", "\n".join(ids))
        results["OpenRouter"] = ("OK", len(ids), f"新增 {added}")
        set_src(con, "OpenRouter", True, len(ids))
    except Exception as e:  # noqa
        set_src(con, "OpenRouter", False, err=f"{type(e).__name__}: {e}")
        results["OpenRouter"] = ("ERR", f"{type(e).__name__}: {e}")

    # 已知不可达的源：只记录，不阻断
    results["LINUX DO 福利区"] = ("SKIP", "本机网络连不通（curl 超时）；用线报酷/Freebie Radar 替代")
    state_set(con, "last_check", ts())
    return results


# ---------------------------------------------------------------- 汇总

def _unpushed(con, urgent_only=False, since=None):
    q = "SELECT * FROM items WHERE 1=1"
    args = []
    if urgent_only:
        q += " AND urgent=1 AND pushed_hourly IS NULL"
    if since:
        q += " AND first_seen>=?"
        args.append(since)
    q += " ORDER BY urgent DESC, score DESC, first_seen DESC LIMIT 9"
    return con.execute(q, args).fetchall()


def hourly(con):
    n = now()
    stamp = n.strftime("%Y-%m-%d %H")
    if state_get(con, "last_hourly") == stamp:
        return None
    items = _unpushed(con, urgent_only=True, since=ts() - 95 * 60)
    if not items:
        state_set(con, "last_hourly", stamp)
        return None
    body = f"⏰ 整点羊毛汇总 · {n.strftime('%m-%d %H:00')}\n共 {len(items)} 条限量/限时（每整点只推一次）\n\n"
    for i, it in enumerate(items, 1):
        body += fmt_item(it, i) + "\n\n"
    con.executemany("UPDATE items SET pushed_hourly=? WHERE id=?", [(stamp, it["id"]) for it in items])
    con.execute("INSERT INTO digests(kind,stamp,body,created_at) VALUES('hourly',?,?,?)", (stamp, body, ts()))
    con.commit()
    state_set(con, "last_hourly", stamp)
    ok, info = wxpusher_send("整点羊毛汇总", body)
    print(("WXPUSHER_OK " if ok else "WXPUSHER_SKIP ") + info)
    return body


def daily(con, force=False):
    n = now()
    stamp = n.strftime("%Y-%m-%d")
    if not force and state_get(con, "last_daily") == stamp:
        return None
    day0 = int(datetime(n.year, n.month, n.day).timestamp())
    items = con.execute("SELECT * FROM items WHERE first_seen>=? ORDER BY urgent DESC, score DESC LIMIT 40", (day0,)).fetchall()
    counts = {c: 0 for c in CAT_ORDER}
    urgent_n = 0
    for it in items:
        if it["cat"] in counts:
            counts[it["cat"]] += 1
        if it["urgent"]:
            urgent_n += 1
    body = f"📰 今日羊毛日报 · {n.strftime('%Y-%m-%d')}（周{WEEK[n.weekday()]}）\n"
    body += f"今日新增 {len(items)} 条 · 限量 {urgent_n} 条 · "
    body += " ".join(f"{CAT_SHORT[c]} {counts[c]}" for c in CAT_ORDER) + "\n"
    body += "（每条：活动内容 / 条件 / 截止 / 入口 / 费用；涉及登录、付款、个人信息的只记录，需你自己操作）\n\n"
    for c in CAT_ORDER:
        sub = [it for it in items if it["cat"] == c]
        if not sub:
            continue
        body += f"━━ {CAT_LABEL[c]} ({len(sub)}) ━━\n"
        for i, it in enumerate(sub[:8], 1):
            body += fmt_item(it, i) + "\n\n"
    if not items:
        body += "（今日暂无新增，或源全部不可达）"
    con.execute("INSERT INTO digests(kind,stamp,body,created_at) VALUES('daily',?,?,?)", (stamp, body, ts()))
    con.commit()
    state_set(con, "last_daily", stamp)
    ok, info = wxpusher_send("今日羊毛日报", body)
    print(("WXPUSHER_OK " if ok else "WXPUSHER_SKIP ") + info)
    return body


# ---------------------------------------------------------------- 面板

def esc(s):
    return html.escape(s or "", quote=True)


def render_dashboard(con):
    n = now()
    day0 = int(datetime(n.year, n.month, n.day).timestamp())
    items = con.execute("SELECT * FROM items ORDER BY first_seen DESC LIMIT 200").fetchall()
    today = [it for it in items if it["first_seen"] >= day0]
    urgent = [it for it in items if it["urgent"] and it["first_seen"] >= day0]
    daily_row = con.execute("SELECT * FROM digests WHERE kind='daily' ORDER BY id DESC LIMIT 1").fetchone()
    hr_row = con.execute("SELECT * FROM digests WHERE kind='hourly' ORDER BY id DESC LIMIT 1").fetchone()
    srcs = con.execute("SELECT * FROM srcs ORDER BY name").fetchall()
    counts = {c: 0 for c in CAT_ORDER}
    for it in today:
        if it["cat"] in counts:
            counts[it["cat"]] += 1

    def li(it):
        return (f'<li><a href="{esc(it["url"])}" target="_blank">{esc(it["title"])}</a>'
                f'<span class="meta">{esc(it["deadline"]) or "—"} · {it["score"]}分</span></li>')

    parts = []
    parts.append('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">')
    parts.append('<meta http-equiv="refresh" content="120">')
    parts.append('<title>羊毛雷达</title>')
    parts.append('<style>body{font-family:-apple-system,"PingFang SC",sans-serif;margin:0;background:#f5f6f8;color:#1d2129}'
                 'header{background:#1d2129;color:#fff;padding:14px 16px}header h1{font-size:18px;margin:0}'
                 'main{padding:12px 14px 40px}.card{background:#fff;border-radius:12px;padding:12px 14px;margin-bottom:12px;'
                 'box-shadow:0 1px 3px rgba(0,0,0,.06)}h2{font-size:15px;margin:0 0 8px}'
                 '.metrics{display:flex;gap:10px;flex-wrap:wrap}.m{flex:1 1 70px;background:#f0f2f5;border-radius:10px;'
                 'padding:8px 10px}.m b{display:block;font-size:20px}.m span{font-size:11px;color:#86909c}'
                 'ul{padding-left:18px;margin:0}li{margin:4px 0;font-size:13px;line-height:1.5}'
                 '.meta{color:#86909c;font-size:11px;margin-left:6px}'
                 '.urgent a{color:#d4380d;font-weight:600}.pre{white-space:pre-wrap;font-size:13px;line-height:1.55;'
                 'background:#f7f8fa;border-radius:8px;padding:10px;overflow-wrap:anywhere}'
                 'table{border-collapse:collapse;width:100%;font-size:12px}td,th{padding:4px 6px;border-bottom:1px solid #eee;text-align:left}'
                 '.ok{color:#1a7f37}.err{color:#c62828}'
                 '</style>')
    parts.append('<header><h1>🐑 羊毛雷达</h1><div style="font-size:12px;color:#86909c">'
                 f'更新 {n.strftime("%Y-%m-%d %H:%M")} · 每 30 分钟自动巡检</div></header><main>')

    # 今日概览
    parts.append('<div class="card"><h2>今日概览</h2><div class="metrics">')
    parts.append(f'<div class="m"><b>{len(today)}</b><span>今日新增</span></div>')
    parts.append(f'<div class="m"><b>{len(urgent)}</b><span>紧急限量</span></div>')
    for c in CAT_ORDER:
        parts.append(f'<div class="m"><b>{counts[c]}</b><span>{CAT_SHORT[c]}</span></div>')
    parts.append('</div></div>')

    # 紧急限量置顶
    parts.append('<div class="card urgent"><h2>🔴 紧急限量置顶</h2>')
    if urgent:
        parts.append('<ul>' + "".join(li(it) for it in urgent[:10]) + '</ul>')
    else:
        parts.append('<p style="color:#86909c;font-size:13px">今日暂无</p>')
    parts.append('</div>')

    # 五类分区
    for c in CAT_ORDER:
        sub = [it for it in items if it["cat"] == c][:8]
        parts.append(f'<div class="card"><h2>{esc(CAT_LABEL[c])}</h2>')
        if sub:
            parts.append('<ul>' + "".join(li(it) for it in sub) + '</ul>')
        else:
            parts.append('<p style="color:#86909c;font-size:13px">暂无</p>')
        parts.append('</div>')

    # 日报
    parts.append('<div class="card"><h2>今日羊毛日报</h2>')
    if daily_row:
        parts.append(f'<div class="pre">{esc(daily_row["body"])}</div>')
    else:
        parts.append('<p style="color:#86909c;font-size:13px">还未生成（每天 8:00）</p>')
    parts.append('</div>')
    if hr_row:
        parts.append('<div class="card"><h2>最近整点汇总</h2><div class="pre">' + esc(hr_row["body"]) + '</div></div>')

    # 信息源状态
    parts.append('<div class="card"><h2>信息源状态</h2><table><tr><th>源</th><th>最近成功</th><th>今日</th><th>错误</th></tr>')
    for s in srcs:
        ok_tm = datetime.fromtimestamp(s["last_ok"]).strftime("%m-%d %H:%M") if s["last_ok"] else "—"
        parts.append(f'<tr><td>{esc(s["name"])}</td><td class="{"ok" if s["last_ok"] else "err"}">{ok_tm}</td>'
                     f'<td>{s["last_count"] or 0}</td><td class="err">{esc((s["last_err"] or "")[:60])}</td></tr>')
    parts.append('</table></div></main>')

    html_text = "".join(parts)
    DASH.write_text(html_text, encoding="utf-8")
    try:
        PHONE_DASH_DIR.mkdir(parents=True, exist_ok=True)
        (PHONE_DASH_DIR / "dashboard.html").write_text(html_text, encoding="utf-8")
    except Exception:
        pass
    return DASH


# ---------------------------------------------------------------- 入口

def do_check(con):
    res = check(con)
    new_today = con.execute(
        "SELECT COUNT(*) n FROM items WHERE first_seen>=?",
        (int(datetime(now().year, now().month, now().day).timestamp()),)).fetchone()["n"]
    lines = []
    for k, v in res.items():
        lines.append(f"{k}: {v}")
    lines.append(f"今日累计新增 {new_today} 条")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="羊毛雷达 woolradar")
    ap.add_argument("cmd", choices=["check", "routine", "hourly", "daily", "dashboard", "list", "status", "testpush"])
    ap.add_argument("-n", type=int, default=30)
    ap.add_argument("--force", action="store_true", help="daily/houdini: 强制重新生成")
    a = ap.parse_args()
    con = db()

    if a.cmd == "check":
        print(do_check(con))
        print(render_dashboard(con))
        return

    if a.cmd == "routine":
        n = now()
        last = int(state_get(con, "last_check", "0") or 0)
        if ts() - last >= 25 * 60:
            print(do_check(con))
        else:
            print(f"跳过抓取（{ts() - last}s 前刚抓过）")
        out = ""
        if n.hour == 8:
            body = daily(con)
            if body:
                out += "===DAILY===\n" + body + "\n===END===\n"
        else:
            body = hourly(con)
            if body:
                out += "===HOURLY===\n" + body + "\n===END===\n"
        print(render_dashboard(con))
        if out:
            print(out)
        else:
            print("本轮无推送")
        return

    if a.cmd == "hourly":
        b = hourly(con)
        print(b or "无（本轮无新的限量，或本小时已推过）")
        print(render_dashboard(con))
        return

    if a.cmd == "daily":
        b = daily(con, force=a.force)
        print(b or "无（今日已生成过）")
        print(render_dashboard(con))
        return

    if a.cmd == "dashboard":
        print(render_dashboard(con))
        return

    if a.cmd == "list":
        rows = con.execute("SELECT * FROM items ORDER BY first_seen DESC LIMIT ?", (a.n,)).fetchall()
        for i, it in enumerate(rows, 1):
            print(fmt_item(it, i))
        return

    if a.cmd == "testpush":
        ok, info = wxpusher_send("羊毛雷达测试", "WxPusher 接入测试：如果你看到这条消息，说明通道已通。")
        print("OK" if ok else "FAIL", info)
        return

    if a.cmd == "status":
        day0 = int(datetime(now().year, now().month, now().day).timestamp())
        n = con.execute("SELECT COUNT(*) c FROM items WHERE first_seen>=?", (day0,)).fetchone()["c"]
        print("今日新增:", n)
        for s in con.execute("SELECT * FROM srcs ORDER BY name"):
            print(" ", s["name"], "ok=", datetime.fromtimestamp(s["last_ok"]).strftime("%m-%d %H:%M") if s["last_ok"] else "-",
                  "count=", s["last_count"], "err=", (s["last_err"] or "")[:80])
        return


if __name__ == "__main__":
    main()
