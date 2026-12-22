import os
import json
import urllib.request
from datetime import datetime, timezone
import pandas as pd

DETAIL_URL = os.getenv(
    "MATCHFOLLOW_DETAIL_URL",
    "https://matchfollow-api.web.app/v1/getLeagueDetail?d=%7B%22leagueId%22%3A%228y39mp1h6jmojxg%22%7D",
)
WEBHOOK_URL = os.getenv("SHEETS_WEBHOOK_URL", "").strip()
REFRESH_URL = os.getenv(
    "RENDER_REFRESH_URL",
    "https://futbol-analiz-render.onrender.com/api/meta?refresh=true",
)
LIG_ADI = os.getenv("LIG_ADI", "Süper Lig")
SEZON_ADI = os.getenv("SEZON_ADI", "2026-2027")

TEAM_ALIASES = {
    "gaziantep": "Gaziantep FK",
    "gaziantep fk": "Gaziantep FK",
    "gaziantep futbol kulübü": "Gaziantep FK",
    "gaziantep bb": "Gaziantep FK",
    "gaziantepspor": "Gaziantep FK",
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


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def post_json(url: str, payload: dict) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def main():
    detail = fetch_json(DETAIL_URL).get("result", {})
    team_names = detail.get("teamNames") or {}
    fixtures = detail.get("fixtures") or []
    team_stats = detail.get("teamStats") or []

    # 1. Maclar satirlari (yalnizca oynanmis / skoru olan maclar)
    maclar_headers = ["Lig", "Sezon", "Tarih", "Ev_Sahibi", "Deplasman", "Ev_Gol", "Dep_Gol", "Toplam_Gol"]
    maclar_rows = []
    for fx in fixtures:
        if not isinstance(fx, dict):
            continue
        hg = fx.get("homeScore")
        ag = fx.get("awayScore")
        if hg in (None, "") or ag in (None, ""):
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
        hg_i, ag_i = int(hg), int(ag)
        maclar_rows.append([LIG_ADI, SEZON_ADI, tarih, ev, dep, hg_i, ag_i, hg_i + ag_i])

    # 2. Takim_Istatistikleri satirlari
    takim_headers = [
        "Lig", "Takim", "Sezon", "MP", "Gls", "Ast", "Sh", "SoT",
        "Keeper_GA", "Poss", "CrdY", "CrdR",
    ]
    ga_map = {}
    for row in maclar_rows:
        _, _, _, ev, dep, hg_i, ag_i, _ = row
        ga_map[ev] = ga_map.get(ev, 0) + ag_i
        ga_map[dep] = ga_map.get(dep, 0) + hg_i

    takim_rows = []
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
        poss = item.get("possession") or item.get("passAccuracy") or ""
        crdy = int(item.get("yellowCards") or 0)
        crdr = int(item.get("redCards") or 0)
        takim_rows.append([
            LIG_ADI, takim, SEZON_ADI, mp, gls, ast, sh, sot,
            ga_map.get(takim, 0), poss, crdy, crdr,
        ])

    pd.DataFrame(maclar_rows, columns=maclar_headers).to_csv("maclar_sync.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(takim_rows, columns=takim_headers).to_csv("takim_ist_sync.csv", index=False, encoding="utf-8-sig")
    print(f"Hazir: {len(maclar_rows)} mac, {len(takim_rows)} takim.")

    if WEBHOOK_URL:
        res = post_json(
            WEBHOOK_URL,
            {
                "lig": LIG_ADI,
                "sezon": SEZON_ADI,
                "maclar_headers": maclar_headers,
                "maclar_rows": maclar_rows,
                "takim_headers": takim_headers,
                "takim_rows": takim_rows,
            },
        )
        print("Sheets webhook yaniti:", res)

    if REFRESH_URL:
        try:
            with urllib.request.urlopen(REFRESH_URL, timeout=30) as resp:
                print("Render refresh status:", resp.status)
        except Exception as exc:
            print("Render refresh uyarisi:", exc)


if __name__ == "__main__":
    main()