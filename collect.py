#!/usr/bin/env python3
"""닌텐도 카탈로그(제목·기종·이미지) + 가격 API + 상세 페이지(브라우저로 읽음: 장르·인원·설명)
→ data/games.json, data/detail.json 저장. 표준 라이브러리 + playwright(상세 읽기용)."""
import datetime as dt, html, json, os, re, sys, time, urllib.request

CATALOG = "https://www.nintendo.com/kr/api/software?sftab=all&spage={}"
PRICE = "https://api.ec.nintendo.com/v1/price?country=KR&lang=ko&ids={}"
STORE = "https://store.nintendo.co.kr"
DATA = "data/games.json"
DETAIL = "data/detail.json"
MAX_DETAIL = int(os.environ.get("MAX_DETAIL", "40"))  # 한 번 실행에 새로 읽는 상세 페이지 수
DELAY = 0.6
KST = dt.timezone(dt.timedelta(hours=9))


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


def walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)


def light(n):
    hw = n.get("hardwareCategory") or ""
    return {
        "id": str(n["nsuid"]),
        "title": " ".join(str(n["title"]).split()),
        "platform": "Switch 2" if "Switch 2" in hw else "Switch",
        "img": (n.get("imageHero") or {}).get("url") or "",
        "release": (n.get("releaseDate") or "")[:10],
        "publisher": n.get("publisher") or "",
        "rating": n.get("rating") or "",
    }


def catalog():
    items = {}
    for p in range(1, 601):
        body = get(CATALOG.format(p), tries=2)
        if body is None:
            break
        try:
            data = json.loads(body)
        except ValueError:
            break
        new = 0
        for n in walk(data):
            if n.get("nsuid") and n.get("title") and str(n["nsuid"]) not in items:
                items[str(n["nsuid"])] = light(n)
                new += 1
        if not new:
            break
    print("카탈로그:", len(items))
    return items


def prices(ids):
    out = {}
    ids = [i for i in ids if re.fullmatch(r"\d{14}", i)]
    for i in range(0, len(ids), 50):
        body = get(PRICE.format(",".join(ids[i:i + 50])))
        if not body:
            continue
        for p in json.loads(body).get("prices", []):
            out[str(p.get("title_id"))] = p
    return out


def apply_price(g, p, today):
    reg, dis = p.get("regular_price"), p.get("discount_price")
    if reg:
        g["price"] = int(float(reg["raw_value"]))
    g["sale"] = None
    if not (reg and dis):
        return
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


def text_lines(body):
    body = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", body)
    body = re.sub(r"<[^>]+>", "\n", body)
    return [s.strip() for s in html.unescape(body).split("\n") if s.strip()]


def after(lines, labels, ok, span=5):
    for i, s in enumerate(lines):
        if s in labels:
            for v in lines[i + 1:i + 1 + span]:
                if ok(v):
                    return v
    return ""


def meta(body, prop):
    for tag in re.findall(r"<meta\b[^>]*>", body, re.I):
        if re.search(rf"""(property|name)=["']{prop}["']""", tag):
            m = re.search(r"""content=(["'])(.*?)\1""", tag, re.S)
            if m:
                return html.unescape(m.group(2)).strip()
    return ""


def description(lines, body):
    """소개 글은 구매 안내 뒤, '※메이커로부터의 설명입니다' 줄 앞에 있다. 못 찾으면 빈 값."""
    end = next((i for i, v in enumerate(lines) if "메이커로부터의 설명입니다" in v), None)
    if end is None:
        return ""
    starts = [i for i, v in enumerate(lines[:end])
              if v == "예약 상품 구매" or "계정에서만 사용이 가능합니다" in v]
    if not starts:
        return ""
    part = [v for v in lines[starts[-1] + 1:end] if v not in ("더보기", "접기", "예약 상품 구매")]
    return "\n".join(part).strip()[:3000]


def detail_info(body):
    """렌더링된 상세 페이지 HTML에서 장르·인원·설명을 뽑는다. 아무것도 없으면 None."""
    lines = text_lines(body)
    genre = after(lines, {"장르"}, lambda v: not re.search(r"\d", v))
    players = after(lines, {"플레이 인원수", "플레이 인원"}, lambda v: re.search(r"\d", v))
    nums = [int(n) for n in re.findall(r"\d+", players)]
    desc = description(lines, body)
    if not (genre or nums or desc):
        return None
    return {
        "genres": [g.strip() for g in re.split(r"[,/、·]", genre) if g.strip()],
        "players": max(nums) if nums else 0,
        "desc": desc,
        "v": 3,
    }


def read_details(ids, details, budget):
    """브라우저(playwright)로 상세 페이지를 열어 읽는다. 이미 읽은 것은 건너뛴다."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("playwright가 없어 상세 정보를 건너뜁니다. (장르·인원·설명 없음)")
        return
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="ko-KR")
        tried = ok = misses = 0
        stop_at = time.time() + 200 * 60  # 제한 시간 전에 멈추고 저장
        for gid in ids:
            if budget <= 0 or time.time() > stop_at:
                break
            budget -= 1
            if misses >= 20:  # 연속 실패 = 사이트가 제한 중. 더 요청하지 않음
                print("  연속 20번 실패해 상세 읽기를 중단합니다.")
                break
            tried += 1
            misses += 1
            info = None
            try:
                res = page.goto(f"{STORE}/{gid}", wait_until="networkidle", timeout=30000)
                if res and res.status >= 400:
                    print(f"  상세 응답 {res.status} {gid}")
                info = detail_info(page.content())
            except Exception as e:
                print(f"  상세 실패 {gid}: {e}")
            if info:
                details[gid] = info
                ok += 1
                misses = 0
                if not info["desc"] and ok <= 3:   # 설명 위치 확인용
                    print(f"  설명 없음 {gid}:", text_lines(page.content())[:120])
            else:
                print(f"  상세 내용 없음 {gid}")
                old_info = details.setdefault(gid, {})   # 계속 실패하는 게임은 뒤로 보냄
                old_info["fails"] = old_info.get("fails", 0) + 1
            time.sleep(DELAY)
        browser.close()
        print(f"상세 시도 {tried} | 성공 {ok}")


def main():
    old = {}
    if os.path.exists(DATA):
        d = json.load(open(DATA, encoding="utf-8"))
        if not d.get("demo"):
            old = {g["id"]: g for g in d["games"]}
    details = json.load(open(DETAIL, encoding="utf-8")) if os.path.exists(DETAIL) else {}

    cat = catalog()
    ids = list(dict.fromkeys(list(cat) + list(old)))
    if not ids:
        sys.exit("게임 목록을 못 가져왔습니다. 로그를 확인하세요. (기존 데이터는 유지)")
    price = prices(ids)
    if not price:
        sys.exit("가격 조회 실패 (기존 데이터는 유지)")

    today = dt.datetime.now(KST).date()
    # 처음 보는 게임에는 발견일을 기록 (ID로 판단, 첫 수집 때는 제외)
    added = {i: today.isoformat() for i in cat if old and i not in old}
    added.update({i: g["added"] for i, g in old.items() if g.get("added")})
    recent = (today - dt.timedelta(days=30)).isoformat()
    # 읽기 순서: 실패가 적은 것 → 새 게임 → 세일 게임 → 나머지
    todo = sorted((i for i in ids if re.fullmatch(r"\d{14}", i) and details.get(i, {}).get("v") != 3),
                  key=lambda i: (details.get(i, {}).get("fails", 0),
                                 added.get(i, "") < recent,
                                 not price.get(i, {}).get("discount_price")))
    read_details(todo, details, MAX_DETAIL)

    now = dt.datetime.now(KST)
    games = []
    for gid in ids:
        g = dict(old.get(gid, {"id": gid}))
        g.update(cat.get(gid, {}))
        if gid in added:
            g["added"] = added[gid]
        x = details.get(gid)
        if x and "genres" in x:
            g["genres"] = x.get("genres", [])
            g["players"] = x.get("players", 0)
        if gid in price:
            apply_price(g, price[gid], now.date().isoformat())
        if g.get("title"):
            games.append(g)
    if not games:
        sys.exit("게임 정보를 하나도 만들지 못했습니다 (기존 데이터는 유지)")

    os.makedirs("data", exist_ok=True)
    json.dump({"updated": now.isoformat(timespec="minutes"), "games": games},
              open(DATA, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(details, open(DETAIL, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"저장 {len(games)}개 | 세일 {sum(bool(g.get('sale')) for g in games)} | "
          f"장르 있음 {sum(bool(g.get('genres')) for g in games)} | 상세 읽은 게임 {sum('genres' in v for v in details.values())}개")


if __name__ == "__main__":
    main()
