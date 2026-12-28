#!/usr/bin/env python3
"""닌텐도 카탈로그 + 가격 + 상세정보 수집기.
수집 현황(collection_status.json)과 상세정보 실패 목록(detail_failures.json)도 저장한다.
"""
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.request

CATALOG = "https://www.nintendo.com/kr/api/software?sftab=all&spage={}"
PRICE = "https://api.ec.nintendo.com/v1/price?country=KR&lang=ko&ids={}"
STORE = "https://store.nintendo.co.kr"
DATA = "data/games.json"
DETAIL = "data/detail.json"
STATUS = "data/collection_status.json"
FAILURES = "data/detail_failures.json"
MAX_DETAIL = int(os.environ.get("MAX_DETAIL", "40"))
FAILURE_DEFER_AFTER = int(os.environ.get("FAILURE_DEFER_AFTER", "5"))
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


def description(lines, body):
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


def read_details(ids, details, budget, title_by_id):
    """미수집 상세정보를 읽고 실행별 시도/성공/실패 통계를 반환한다."""
    stats = {"tried": 0, "success": 0, "failed": 0, "stopped_reason": "완료 또는 대상 없음"}
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        stats["stopped_reason"] = "Playwright 미설치"
        print("playwright가 없어 상세 정보를 건너뜁니다.")
        return stats

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="ko-KR")
        misses = 0
        stop_at = time.time() + 200 * 60
        for gid in ids:
            if stats["tried"] >= budget:
                stats["stopped_reason"] = "1회 실행 수집 한도 도달"
                break
            if time.time() > stop_at:
                stats["stopped_reason"] = "200분 실행 시간 제한"
                break
            if misses >= 20:
                stats["stopped_reason"] = "연속 20회 실패로 사이트 부하 방지 중단"
                print("  연속 20번 실패해 상세 읽기를 중단합니다.")
                break

            stats["tried"] += 1
            misses += 1
            info = None
            error = "상세 페이지에서 유효한 장르·인원·설명을 찾지 못함"
            try:
                res = page.goto(f"{STORE}/{gid}", wait_until="networkidle", timeout=30000)
                if res and res.status >= 400:
                    error = f"HTTP {res.status} 응답"
                    print(f"  상세 응답 {res.status} {gid}")
                else:
                    info = detail_info(page.content())
            except Exception as e:
                error = str(e)[:500]
                print(f"  상세 실패 {gid}: {e}")

            attempted_at = dt.datetime.now(KST).isoformat(timespec="seconds")
            old_info = details.get(gid, {})
            if info:
                # 성공해도 과거 실패 이력은 보존한다. 단, 미해결 실패 목록에서는 제외된다.
                for key in ("fails", "first_failed_at", "last_attempt", "last_error", "failure_history"):
                    if key in old_info:
                        info[key] = old_info[key]
                details[gid] = info
                stats["success"] += 1
                misses = 0
                print(f"  성공 {stats['success']}/{budget}: {title_by_id.get(gid, gid)}")
            else:
                # 누적 횟수와 시각별 이력을 함께 저장한다.
                old_info = dict(old_info)
                old_fails = int(old_info.get("fails", 0) or 0)
                history = old_info.get("failure_history", [])
                if not isinstance(history, list):
                    history = []
                # 구버전 데이터는 누적 횟수/최근 시각만 있으므로 개별 과거 시각은 복원할 수 없다.
                # 기존 횟수와 마지막으로 저장된 시각을 별도 이력 항목으로 보존한다.
                if old_fails > 0 and not history:
                    history.append({
                        "at": old_info.get("last_attempt", ""),
                        "error": "이전 버전에서 누적된 실패 기록(개별 실패 시각은 미보존)",
                        "legacy": True,
                        "count": old_fails,
                    })
                old_info["fails"] = old_fails + 1
                old_info["first_failed_at"] = old_info.get("first_failed_at") or attempted_at
                old_info["last_attempt"] = attempted_at
                old_info["last_error"] = error
                history.append({"at": attempted_at, "error": error})
                old_info["failure_history"] = history
                details[gid] = old_info
                stats["failed"] += 1
                print(f"  실패 누적 {old_info['fails']}회: {title_by_id.get(gid, gid)} ({gid})")
            time.sleep(DELAY)
        browser.close()
    print(f"이번 실행 상세 시도 {stats['tried']} | 성공 {stats['success']} | 실패 {stats['failed']}")
    return stats


def save_json(path, value):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, separators=(",", ":"))


def main():
    os.makedirs("data", exist_ok=True)
    old = {}
    if os.path.exists(DATA):
        with open(DATA, encoding="utf-8") as f:
            d = json.load(f)
        if not d.get("demo"):
            old = {g["id"]: g for g in d["games"]}
    if os.path.exists(DETAIL):
        with open(DETAIL, encoding="utf-8") as f:
            details = json.load(f)
    else:
        details = {}

    cat = catalog()
    ids = list(dict.fromkeys(list(cat) + list(old)))
    if not ids:
        sys.exit("게임 목록을 못 가져왔습니다. 로그를 확인하세요. (기존 데이터는 유지)")
    price = prices(ids)
    if not price:
        sys.exit("가격 조회 실패 (기존 데이터는 유지)")

    today = dt.datetime.now(KST).date()
    added = {i: today.isoformat() for i in cat if old and i not in old}
    added.update({i: g["added"] for i, g in old.items() if g.get("added")})
    recent = (today - dt.timedelta(days=30)).isoformat()
    eligible_ids = [i for i in ids if re.fullmatch(r"\d{14}", i)]
    todo = [i for i in eligible_ids if details.get(i, {}).get("v") != 3]
    # 실패 5회 이상은 반복 실패로 분류해 뒤로 보낸다. 영구 제외하지는 않는다.
    todo.sort(key=lambda i: (
        details.get(i, {}).get("fails", 0) >= FAILURE_DEFER_AFTER,
        details.get(i, {}).get("fails", 0),
        added.get(i, "") < recent,
        not price.get(i, {}).get("discount_price"),
    ))

    completed_before = sum(details.get(i, {}).get("v") == 3 for i in eligible_ids)
    print("\n===== 수집 시작 현황 =====")
    print(f"전체 게임 {len(ids):,}개 | 상세정보 대상 {len(eligible_ids):,}개")
    print(f"상세정보 완료 {completed_before:,}개 | 미수집 {len(eligible_ids) - completed_before:,}개")
    print(f"이번 실행 시도 한도 {MAX_DETAIL}개 | 반복 실패 기준 {FAILURE_DEFER_AFTER}회 이상")

    title_by_id = {i: cat.get(i, old.get(i, {})).get("title", i) for i in ids}
    run_stats = read_details(todo, details, MAX_DETAIL, title_by_id)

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

    # 완료 판정은 상세정보 버전(v=3) 기준이며, 전체 게임 수를 고정하지 않는다.
    eligible_ids = [i for i in ids if re.fullmatch(r"\d{14}", i)]
    completed = [i for i in eligible_ids if details.get(i, {}).get("v") == 3]
    pending = [i for i in eligible_ids if details.get(i, {}).get("v") != 3]
    failed = [i for i in pending if details.get(i, {}).get("fails", 0) > 0]
    repeated = [i for i in failed if details.get(i, {}).get("fails", 0) >= FAILURE_DEFER_AFTER]
    pct = round(len(completed) / len(eligible_ids) * 100, 1) if eligible_ids else 0.0

    status = {
        "updated": now.isoformat(timespec="minutes"),
        "total_games": len(games),
        "detail_target_games": len(eligible_ids),
        "detail_completed": len(completed),
        "detail_pending": len(pending),
        "detail_completion_percent": pct,
        "failed_games": len(failed),
        "repeated_failure_games": len(repeated),
        "failure_defer_after": FAILURE_DEFER_AFTER,
        "max_detail_per_run": MAX_DETAIL,
        "last_run": run_stats,
    }
    failure_report = []
    for gid in sorted(failed, key=lambda i: (-details[i].get("fails", 0), title_by_id.get(i, i))):
        failure_report.append({
            "id": gid,
            "title": title_by_id.get(gid, gid),
            "fails": details[gid].get("fails", 0),
            "first_failed_at": details[gid].get("first_failed_at", ""),
            "last_attempt": details[gid].get("last_attempt", ""),
            "last_error": details[gid].get("last_error", ""),
            "failure_history": details[gid].get("failure_history", []),
            "priority": "반복 실패·후순위" if details[gid].get("fails", 0) >= FAILURE_DEFER_AFTER else "일반 재시도",
        })

    save_json(DATA, {"updated": now.isoformat(timespec="minutes"), "games": games})
    save_json(DETAIL, details)
    save_json(STATUS, status)
    save_json(FAILURES, {"updated": now.isoformat(timespec="minutes"), "count": len(failure_report), "games": failure_report})

    print("\n===== 수집 완료 현황 =====")
    print(f"전체 게임 {len(games):,}개 | 상세정보 대상 {len(eligible_ids):,}개")
    print(f"상세정보 완료 {len(completed):,}개 | 미수집 {len(pending):,}개 | 완료율 {pct}%")
    print(f"실패 이력 게임 {len(failed):,}개 | 반복 실패(>{FAILURE_DEFER_AFTER - 1}회) {len(repeated):,}개")
    print(f"이번 실행: 시도 {run_stats['tried']} | 성공 {run_stats['success']} | 실패 {run_stats['failed']}")
    print(f"저장: {DATA}, {DETAIL}, {STATUS}, {FAILURES}")


if __name__ == "__main__":
    main()
