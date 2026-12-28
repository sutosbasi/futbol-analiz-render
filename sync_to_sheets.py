import os
import json
import math
import urllib.parse
import urllib.request
from datetime import datetime, timezone
import pandas as pd

BASE_DETAIL_URL = os.getenv(
    "MATCHFOLLOW_DETAIL_BASE_URL",
    "https://matchfollow-api.web.app/v1/getLeagueDetail?d=",
)
BASE_STATS_URL = os.getenv(
    "MATCHFOLLOW_STATS_BASE_URL",
    "https://matchfollow-api.web.app/v1/getLeagueStats?d=",
)
WEBHOOK_URL = os.getenv("SHEETS_WEBHOOK_URL", "").strip()
REFRESH_URL = os.getenv(
    "RENDER_REFRESH_URL",
    "https://futbol-analiz-render.onrender.com/api/meta?refresh=true",
)
DEFAULT_SEZON = os.getenv("SEZON_ADI", "2026-2027")
POSS_OUTPUT_MODE = os.getenv("POSS_OUTPUT_MODE", "ratio").strip().lower()  # "ratio" | "percent"

# Henuz baslamamis / oynanmamis durum etiketleri (API'nin 0-0 dondugu kayitlari elemek icin)
UNPLAYED_STATUSES = {
    "ns",
    "scheduled",
    "upcoming",
    "not_started",
    "not started",
    "fixture",
    "postponed",
    "cancelled",
    "canceled",
    "tbd",
}

LEAGUES = [
    {"lig": "Süper Lig", "sezon": "2026-2027", "league_id": "8y39mp1h6jmojxg"},
    {"lig": "Premier Lig", "sezon": "2026-2027", "league_id": "jednm9whz0ryox8"},
    {"lig": "Bundesliga", "sezon": "2026-2027", "league_id": "gy0or5jhg6qwzv3"},
    {"lig": "La liga", "sezon": "2026-2027", "league_id": "vl7oqdehlyr510j"},
    {"lig": "Serie A", "sezon": "2026-2027", "league_id": "4zp5rzghp5q82w1"},
]

TEAM_ALIASES = {
    "gaziantep": "Gaziantep FK",
    "gaziantep fk": "Gaziantep FK",
    "gaziantep futbol kulübü": "Gaziantep FK",
    "gaziantep bb": "Gaziantep FK",
    "gaziantepspor": "Gaziantep FK",
    "besiktas": "Beşiktaş",
    "besiktas jk": "Beşiktaş",
    "beşiktaş jk": "Beşiktaş",
    "fenerbahce": "Fenerbahçe",
    "fenerbahce spor kulubu": "Fenerbahçe",
    "fenerbahçe spor kulübü": "Fenerbahçe",
    "amedspor": "Amed Sportif Faaliyetler",
    "kasimpasa": "Kasımpaşa",
    "kasımpaşa sk": "Kasımpaşa",
    "istanbul basaksehir": "İstanbul Başakşehir FK",
    "caykur rizespor": "Çaykur Rizespor",
    "corum fk": "Çorum FK",
    "erzurumspor fk": "Erzurumspor FK",
    "kocaelispor": "Kocaelispor",
    "goztepe": "Göztepe",
    "genclerbirligi": "Gençlerbirliği",
    "genclerbirligi s.k.": "Gençlerbirliği",
    "eyupspor": "Eyüpspor",
}


def canon(name: object) -> str:
    if isinstance(name, dict):
        name = name.get("name", "")
    raw = str(name or "").strip()
    if not raw or raw.lower() == "nan":
        return ""
    return TEAM_ALIASES.get(" ".join(raw.lower().split()), raw)


def parse_possession_value(raw: object) -> float | None:
    if raw is None or raw == "":
        return None
    text = str(raw).replace("%", "").replace(",", ".").strip()
    if not text:
        return None
    try:
        val = float(text)
    except (TypeError, ValueError):
        return None
    if math.isnan(val) or math.isinf(val):
        return None

    # API'den 6140 / 8600 gibi kaymis deger gelirse once 0-100 bandina cek
    while val > 100.0:
        val /= 10.0

    # 0-1 arasi oran geldiyse (or. 0.614) yuzde puanina (61.4) esitle
    pct = val * 100.0 if (0.0 < val <= 1.0) else val
    if not (0.0 <= pct <= 100.0):
        return None

    pct = round(pct, 2)
    if POSS_OUTPUT_MODE == "percent":
        return pct
    return round(pct / 100.0, 4)


def normalize_possession(item: dict) -> float | str:
    # passAccuracy bilincli olarak fallback alinmaz; aksi halde Poss yerine pas isabeti gelir.
    for key in ("possession", "poss", "possessionPct", "possession_pct"):
        if key in item and item.get(key) not in (None, ""):
            parsed = parse_possession_value(item.get(key))
            if parsed is not None:
                return parsed
    return ""


def build_detail_url(league_id: str) -> str:
    payload = json.dumps({"leagueId": league_id}, separators=(",", ":"))
    return f"{BASE_DETAIL_URL}{urllib.parse.quote(payload)}"


def build_stats_url(league_id: str, category: str = "possession", scope: str = "team") -> str:
    payload = json.dumps(
        {
            "category": category,
            "leagueId": league_id,
            "position": None,
            "scope": scope,
        },
        separators=(",", ":"),
    )
    return f"{BASE_STATS_URL}{urllib.parse.quote(payload)}"


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def fetch_possession_map(league_id: str) -> tuple[dict[str, float], dict[str, float]]:
    data = fetch_json(build_stats_url(league_id, category="possession", scope="team")).get("result") or {}
    categories = data.get("categories") or []

    by_id: dict[str, float] = {}
    by_name: dict[str, float] = {}

    for cat in categories:
        if not isinstance(cat, dict):
            continue
        if cat.get("key") not in ("possession", None):
            continue
        for entry in cat.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            parsed = parse_possession_value(entry.get("value"))
            if parsed is None:
                continue
            tid = str(entry.get("teamId") or entry.get("id") or "").strip()
            tname = canon(entry.get("teamName") or entry.get("name") or "")
            if tid:
                by_id[tid] = parsed
            if tname:
                by_name[tname] = parsed

    return by_id, by_name


def post_json(url: str, payload: dict) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        raw = resp.read().decode("utf-8", "ignore")
        try:
            return json.loads(raw)
        except Exception:
            raise RuntimeError(f"Webhook JSON degil (HTTP {resp.status}): {raw[:300]}")


def is_fixture_finished(fx: dict, now_ts: int) -> bool:
    hg = fx.get("homeScore")
    ag = fx.get("awayScore")
    if hg in (None, "") or ag in (None, ""):
        return False

    status = str(
        fx.get("status")
        or fx.get("state")
        or fx.get("matchStatus")
        or ""
    ).strip().lower()
    if status in UNPLAYED_STATUSES:
        return False

    if fx.get("isFinished") is False or fx.get("played") is False:
        return False

    kickoff = fx.get("kickoff")
    if kickoff:
        try:
            # Mac baslangicindan itibaren en az 90 dk gecmeden gelen 0-0 degerleri atla
            if int(kickoff) + 5400 > now_ts and int(hg) == 0 and int(ag) == 0:
                return False
        except (TypeError, ValueError):
            pass

    return True


def sync_league(cfg: dict, now_ts: int) -> tuple[list[list], list[list]]:
    lig_adi = str(cfg.get("lig") or "").strip()
    sezon_adi = str(cfg.get("sezon") or DEFAULT_SEZON).strip()
    league_id = str(cfg.get("league_id") or "").strip()

    detail = fetch_json(build_detail_url(league_id)).get("result", {})
    team_names = detail.get("teamNames") or {}
    fixtures = detail.get("fixtures") or []
    team_stats = detail.get("teamStats") or []

    poss_by_id, poss_by_name = {}, {}
    try:
        poss_by_id, poss_by_name = fetch_possession_map(league_id)
    except Exception as exc:
        print(f"[{lig_adi}] Possession stats uyarisi:", exc)

    # 1. Maclar satirlari (E-Tablolar 10 sutun duzenine uyumlu)
    maclar_headers = [
        "Tarih", "Sezon", "Lig", "Ev_Sahibi", "Deplasman",
        "Ev_Gol", "Dep_Gol", "Sonuc", "Toplam_Gol", "KG_Var_Yok",
    ]
    maclar_rows = []
    skipped_upcoming = 0

    for fx in fixtures:
        if not isinstance(fx, dict):
            continue
        if not is_fixture_finished(fx, now_ts):
            skipped_upcoming += 1
            continue

        ev = canon(team_names.get(str(fx.get("homeTeamId", "")), fx.get("homeTeamId", "")))
        dep = canon(team_names.get(str(fx.get("awayTeamId", "")), fx.get("awayTeamId", "")))
        if not ev or not dep:
            continue

        kickoff = fx.get("kickoff")
        tarih = (
            datetime.fromtimestamp(int(kickoff), tz=timezone.utc).strftime("%Y-%m-%d")
            if kickoff
            else ""
        )
        hg_i, ag_i = int(fx.get("homeScore")), int(fx.get("awayScore"))
        sonuc = "1" if hg_i > ag_i else ("2" if ag_i > hg_i else "0")
        kg = "Var" if (hg_i > 0 and ag_i > 0) else "Yok"
        maclar_rows.append([
            tarih, sezon_adi, lig_adi, ev, dep,
            hg_i, ag_i, sonuc, hg_i + ag_i, kg,
        ])

    # 2. Takim_Istatistikleri satirlari
    takim_headers = [
        "Lig", "Takim", "Sezon", "MP", "Gls", "Ast", "Sh", "SoT",
        "Keeper_GA", "Poss", "CrdY", "CrdR",
    ]
    ga_map = {}
    for row in maclar_rows:
        _, _, _, ev, dep, hg_i, ag_i, _, _, _ = row
        ga_map[ev] = ga_map.get(ev, 0) + ag_i
        ga_map[dep] = ga_map.get(dep, 0) + hg_i

    takim_rows = []
    poss_values = []

    for item in team_stats:
        if not isinstance(item, dict):
            continue
        tid = str(item.get("teamId") or "")
        takim = canon(item.get("name") or team_names.get(tid) or tid)
        if not takim:
            continue
        mp = int(item.get("matches") or 0)
        gls = int(item.get("goals") or 0)
        ast = int(item.get("assists") or 0)
        sh = int(item.get("shots") or 0)
        sot = int(item.get("shotsOnTarget") or 0)

        poss: float | str = ""
        if tid and tid in poss_by_id:
            poss = poss_by_id[tid]
        elif takim in poss_by_name:
            poss = poss_by_name[takim]
        else:
            poss = normalize_possession(item)

        if isinstance(poss, float):
            poss_values.append(poss)

        crdy = int(item.get("yellowCards") or 0)
        crdr = int(item.get("redCards") or 0)
        takim_rows.append([
            lig_adi, takim, sezon_adi, mp, gls, ast, sh, sot,
            ga_map.get(takim, 0), poss, crdy, crdr,
        ])

    avg_poss_pct = (
        round(
            sum(v * 100.0 if POSS_OUTPUT_MODE == "ratio" else v for v in poss_values)
            / len(poss_values),
            2,
        )
        if poss_values
        else None
    )
    poss_note = (
        f", avg_poss={avg_poss_pct}% ({len(poss_values)}/{len(takim_rows)} takim)"
        if avg_poss_pct is not None
        else ", avg_poss=bos"
    )
    if avg_poss_pct is not None and not (45.0 <= avg_poss_pct <= 55.0):
        poss_note += " (UYARI: 50 civarinda degil)"

    print(
        f"[{lig_adi} / {sezon_adi}] Hazir: {len(maclar_rows)} mac "
        f"(atlanan gelecek/oynanmamis: {skipped_upcoming}), {len(takim_rows)} takim{poss_note}."
    )

    if WEBHOOK_URL:
        res = post_json(
            WEBHOOK_URL,
            {
                "lig": lig_adi,
                "sezon": sezon_adi,
                "maclar_headers": maclar_headers,
                "maclar_rows": maclar_rows,
                "takim_headers": takim_headers,
                "takim_rows": takim_rows,
            },
        )
        print(f"[{lig_adi}] Sheets webhook yaniti:", res)

    return maclar_rows, takim_rows


def main():
    maclar_headers = [
        "Tarih", "Sezon", "Lig", "Ev_Sahibi", "Deplasman",
        "Ev_Gol", "Dep_Gol", "Sonuc", "Toplam_Gol", "KG_Var_Yok",
    ]
    takim_headers = [
        "Lig", "Takim", "Sezon", "MP", "Gls", "Ast", "Sh", "SoT",
        "Keeper_GA", "Poss", "CrdY", "CrdR",
    ]

    now_ts = int(datetime.now(timezone.utc).timestamp())
    all_maclar = []
    all_takim = []

    for cfg in LEAGUES:
        try:
            m_rows, t_rows = sync_league(cfg, now_ts)
            all_maclar.extend(m_rows)
            all_takim.extend(t_rows)
        except Exception as exc:
            print(f"[{cfg.get('lig')}] HATA:", exc)

    pd.DataFrame(all_maclar, columns=maclar_headers).to_csv("maclar_sync.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(all_takim, columns=takim_headers).to_csv("takim_ist_sync.csv", index=False, encoding="utf-8-sig")
    print(f"Toplam hazir: {len(all_maclar)} mac, {len(all_takim)} takim.")

    if REFRESH_URL:
        try:
            with urllib.request.urlopen(REFRESH_URL, timeout=30) as resp:
                print("Render refresh status:", resp.status)
        except Exception as exc:
            print("Render refresh uyarisi:", exc)


if __name__ == "__main__":
    main()