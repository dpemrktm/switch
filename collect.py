#!/usr/bin/env python3
"""한국 닌텐도 스토어의 게임·세일 정보를 모아 data/games.json 에 저장 (표준 라이브러리만 사용)"""
import datetime as dt, html, json, os, re, sys, time, urllib.parse, urllib.request

STORE = "https://store.nintendo.co.kr"
CATALOG = "https://www.nintendo.com/kr/api/software?sftab=all&spage={}"
PRICE = "https://api.ec.nintendo.com/v1/price?country=KR&lang=ko&ids={}"
DATA = "data/games.json"
MAX_DETAIL = int(os.environ.get("MAX_DETAIL", "1200"))   # 한 번에 새로 읽는 상세 페이지 수
DELAY = 0.6
KST = dt.timezone(dt.timedelta(hours=9))
ID_RE = re.compile(r"(?<!\d)(700[1-9]0{3}\d{7})(?!\d)")

def get(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (SwitchSale personal tracker)", "Accept-Language": "ko-KR"})
            with urllib.request.urlopen(req, timeout=30) as r:
                time.sleep(DELAY)
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            print(f"  실패({i+1}) {url}: {e}")
            time.sleep(3 * (i + 1))
    return None

def sale_ids():
    """스토어 SALE 목록. 새 ID가 더 안 나오면 중단"""
    found = []
    seen = set()
    for p in range(1, 201):
        body = get(f"{STORE}/digital/sale?p={p}")
        if body is None:
            break
        new = [i for i in dict.fromkeys(ID_RE.findall(body)) if i not in seen]
        if not new:
            break
        seen.update(new); found += new
    print("세일 목록:", len(found))
    return found

def walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values(): yield from walk(v)
    elif isinstance(node, list):
        for v in node: yield from walk(v)

def catalog_ids():
    """전체 카탈로그(보조). 응답 구조가 달라도 ID만 뽑아 사용, 실패하면 세일 목록만 사용"""
    seen = {}
    for p in range(1, 601):
        body = get(CATALOG.format(p), tries=2)
        if body is None:
            break
        new = [i for i in ID_RE.findall(body) if i not in seen]
        if not new:
            break
        seen.update(dict.fromkeys(new))
    print("전체 카탈로그:", len(seen))
    return list(seen)

def text_lines(body):
    body = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", body)
    body = re.sub(r"<[^>]+>", "\n", body)
    return [s.strip() for s in html.unescape(body).split("\n") if s.strip()]

def after(lines, labels, ok, span=5):
    for i, s in enumerate(lines):
        if s in labels:
            for v in lines[i + 1:i + 1 + span]:
                if ok(v): return v
    return ""

def meta(body, prop):
    for tag in re.findall(r"<meta\b[^>]*>", body, re.I):
        if re.search(rf"""(property|name)=["']{prop}["']""", tag):
            m = re.search(r"""content=(["'])(.*?)\1""", tag, re.S)
            if m: return html.unescape(m.group(2)).strip()
    return ""

def parse_detail(body):
    lines = text_lines(body)
    title = meta(body, "og:title")
    if not title:
        m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", body)
        title = " ".join(text_lines(m.group(1))) if m else ""
    genre = after(lines, {"장르"}, lambda v: not re.search(r"\d", v))
    players = after(lines, {"플레이 인원수", "플레이 인원"}, lambda v: re.search(r"\d", v))
    nums = [int(n) for n in re.findall(r"\d+", players)]
    hw = after(lines, {"대응 기종", "대상 기종"}, lambda v: "Switch" in v)
    return {
        "title": title,
        "img": meta(body, "og:image"),
        "genres": [g.strip() for g in re.split(r"[,/、·]", genre) if g.strip()],
        "players": max(nums) if nums else 0,
        "platform": "Switch 2" if "Switch 2" in hw or "Switch 2 Edition" in title else "Switch",
        "checked": bool(title),
    }

def prices(ids):
    out = {}
    for i in range(0, len(ids), 50):
        body = get(PRICE.format(",".join(ids[i:i + 50])))
        if not body: continue
        for p in json.loads(body).get("prices", []):
            out[str(p.get("title_id"))] = p
    return out

def apply_price(g, p, today):
    reg, dis = p.get("regular_price"), p.get("discount_price")
    if reg: g["price"] = int(float(reg["raw_value"]))
    g["sale"] = None
    if not (reg and dis): return
    s = {"price": int(float(dis["raw_value"])), "regular": g["price"],
         "start": dis.get("start_datetime", ""), "end": dis.get("end_datetime", ""), "seen": today}
    g["sale"] = s
    hist = g.setdefault("history", [])
    for i, h in enumerate(hist):
        if h["start"] == s["start"] and h["price"] == s["price"]:
            hist[i] = s
            break
    else:
        hist.append(s)
    del hist[:-20]

def main():
    old = {}
    if os.path.exists(DATA):
        d = json.load(open(DATA, encoding="utf-8"))
        if not d.get("demo"):
            old = {g["id"]: g for g in d["games"]}
        on_sale = sale_ids()
    ids = list(dict.fromkeys(on_sale + list(old) + catalog_ids()))
    if not ids:
        sys.exit("게임 목록을 못 가져왔습니다. 로그를 확인하세요. (기존 데이터는 유지)")
    price = prices(ids)
    if not price:
        sys.exit("가격 조회 실패 (기존 데이터는 유지)")
    ids.sort(key=lambda i: not price.get(i, {}).get("discount_price"))
    budget = MAX_DETAIL
    now = dt.datetime.now(KST)
    games = []
    for gid in ids:                      # 세일 게임이 먼저 처리됨
        g = old.get(gid, {"id": gid})
        if not g.get("checked") and budget > 0:
            budget -= 1
            body = get(f"{STORE}/{gid}", tries=2)
            if body: g.update(parse_detail(body))
        if gid in price:
            apply_price(g, price[gid], now.date().isoformat())
        if g.get("title"):
            games.append(g)
    if not games:
        sys.exit("상세 정보를 하나도 읽지 못했습니다 (기존 데이터는 유지)")
    os.makedirs("data", exist_ok=True)
    json.dump({"updated": now.isoformat(timespec="minutes"), "games": games},
              open(DATA, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    n = len(games)
    print(f"저장 {n}개 | 장르 있음 {sum(bool(g.get('genres')) for g in games)} | 인원 있음 {sum(bool(g.get('players')) for g in games)} | 이미지 있음 {sum(bool(g.get('img')) for g in games)} | 세일 {sum(bool(g.get('sale')) for g in games)}")

if __name__ == "__main__":
    main()
