import os
import time
import math
import traceback
import threading
import urllib.request
from typing import Dict, Any, List
from urllib.parse import quote
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="Futbol Analiz ve Tahmin Sistemi", version="3.1.2")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

PUB_BASE_URL = os.getenv(
    "PUB_BASE_URL",
    "https://docs.google.com/spreadsheets/d/e/2PACX-1vTtqBM1_NZVLYBt8UsVoF-JhVLqmiqIuRdQ0exYjzHkz2HODP8VotAfitZdBuwjjxXmiRPVhWcm1yE5/pub",
)

GID_MACLAR = os.getenv("GID_MACLAR", "")
GID_TAKIM_IST = os.getenv("GID_TAKIM_IST", "")
GID_COKLU_SEZON = os.getenv("GID_COKLU_SEZON", "")

MACLAR_CSV_URL = os.getenv(
    "MACLAR_CSV_URL",
    f"{PUB_BASE_URL}?gid={GID_MACLAR}&single=true&output=csv" if GID_MACLAR else f"{PUB_BASE_URL}?output=csv",
)
TAKIM_IST_CSV_URL = os.getenv(
    "TAKIM_IST_CSV_URL",
    f"{PUB_BASE_URL}?gid={GID_TAKIM_IST}&single=true&output=csv" if GID_TAKIM_IST else "",
)
COKLU_SEZON_CSV_URL = os.getenv(
    "COKLU_SEZON_CSV_URL",
    f"{PUB_BASE_URL}?gid={GID_COKLU_SEZON}&single=true&output=csv" if GID_COKLU_SEZON else "",
)

CACHE_TTL = int(os.getenv("CACHE_TTL_SECONDS", "600"))
_cache: Dict[str, Any] = {"timestamp": 0, "data": None}

RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip()
KEEPALIVE_INTERVAL = int(os.getenv("KEEPALIVE_INTERVAL_SECONDS", "600"))


def _keepalive_loop():
    if not RENDER_EXTERNAL_URL:
        return
    health_url = RENDER_EXTERNAL_URL.rstrip("/") + "/api/health"
    while True:
        time.sleep(KEEPALIVE_INTERVAL)
        try:
            with urllib.request.urlopen(health_url, timeout=15) as resp:
                resp.read()
        except Exception:
            pass


@app.on_event("startup")
def start_keepalive_thread():
    if RENDER_EXTERNAL_URL:
        t = threading.Thread(target=_keepalive_loop, daemon=True)
        t.start()


def _clean_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(
        series.astype(str).str.replace("%", "", regex=False).str.replace(",", ".", regex=False).str.strip(),
        errors="coerce",
    ).fillna(0.0)


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or (isinstance(val, float) and math.isnan(val)):
            return default
        num = pd.to_numeric(str(val).replace(",", ".").strip(), errors="coerce")
        if pd.isna(num):
            return default
        return int(round(float(num)))
    except Exception:
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None:
            return default
        num = pd.to_numeric(str(val).replace("%", "").replace(",", ".").strip(), errors="coerce")
        if pd.isna(num):
            return default
        return float(num)
    except Exception:
        return default


def load_sheets_data(force_refresh: bool = False) -> Dict[str, pd.DataFrame]:
    now = time.time()
    if not force_refresh and _cache["data"] is not None and (now - _cache["timestamp"] < CACHE_TTL):
        return _cache["data"]

    if not TAKIM_IST_CSV_URL or not COKLU_SEZON_CSV_URL:
        raise HTTPException(
            status_code=500,
            detail="Takim_Istatistikleri ve Coklu_Sezon_Ozet sekmelerinin CSV linkleri (veya GID numaralari) Render Environment Variables icinde tanimlanmalidir.",
        )

    try:
        df_maclar = pd.read_csv(MACLAR_CSV_URL)
        df_takim = pd.read_csv(TAKIM_IST_CSV_URL)
        df_coklu = pd.read_csv(COKLU_SEZON_CSV_URL)
    except Exception as e:
        if _cache["data"] is not None:
            return _cache["data"]
        raise HTTPException(status_code=502, detail=f"Yayinlanan CSV verisi okunamadi: {str(e)}")

    df_maclar.columns = [str(c).strip() for c in df_maclar.columns]
    df_takim.columns = [str(c).strip() for c in df_takim.columns]
    df_coklu.columns = [str(c).strip() for c in df_coklu.columns]

    for df in (df_maclar, df_takim, df_coklu):
        for col in ("Lig", "Takim", "Ev_Sahibi", "Deplasman", "Sezon", "Son_Sezon", "Ilk_Sezon", "Tarih"):
            if col in df.columns:
                df[col] = df[col].astype(str).str.strip()

    for col in ["Ev_Gol", "Dep_Gol", "Toplam_Gol"]:
        if col in df_maclar.columns:
            df_maclar[col] = _clean_numeric(df_maclar[col])

    num_cols_takim = [
        "MP", "Gls", "Ast", "Gls_pm", "Sh", "Sh_pm", "SoT", "SoT_pm",
        "SoT_pct", "G_per_SoT", "G_per_Sh", "Poss", "GA", "Keeper_GA",
        "GA_pm", "Keeper_GA_pm", "CrdY", "CrdR"
    ]
    for col in num_cols_takim:
        if col in df_takim.columns:
            df_takim[col] = _clean_numeric(df_takim[col])

    df_takim_latest = df_takim.drop_duplicates(subset=["Lig", "Takim"], keep="last").copy()
    if "MP" in df_takim_latest.columns:
        mask_mp = df_takim_latest["MP"] > 0
        if "Gls" in df_takim_latest.columns:
            df_takim_latest.loc[mask_mp, "Gls_pm"] = df_takim_latest.loc[mask_mp, "Gls"] / df_takim_latest.loc[mask_mp, "MP"]
        ga_col = "Keeper_GA" if "Keeper_GA" in df_takim_latest.columns else ("GA" if "GA" in df_takim_latest.columns else None)
        if ga_col:
            df_takim_latest["Keeper_GA"] = _clean_numeric(df_takim_latest[ga_col])
            df_takim_latest.loc[mask_mp, "GA_pm"] = df_takim_latest.loc[mask_mp, "Keeper_GA"] / df_takim_latest.loc[mask_mp, "MP"]
            df_takim_latest.loc[mask_mp, "Keeper_GA_pm"] = df_takim_latest.loc[mask_mp, "GA_pm"]
        if "Sh" in df_takim_latest.columns:
            df_takim_latest.loc[mask_mp, "Sh_pm"] = df_takim_latest.loc[mask_mp, "Sh"] / df_takim_latest.loc[mask_mp, "MP"]
        if "SoT" in df_takim_latest.columns:
            df_takim_latest.loc[mask_mp, "SoT_pm"] = df_takim_latest.loc[mask_mp, "SoT"] / df_takim_latest.loc[mask_mp, "MP"]

    if "Sh" in df_takim_latest.columns:
        mask_sh = df_takim_latest["Sh"] > 0
        if "SoT" in df_takim_latest.columns:
            df_takim_latest.loc[mask_sh, "SoT_pct"] = (df_takim_latest.loc[mask_sh, "SoT"] / df_takim_latest.loc[mask_sh, "Sh"]) * 100
        if "Gls" in df_takim_latest.columns:
            df_takim_latest.loc[mask_sh, "G_per_Sh"] = (df_takim_latest.loc[mask_sh, "Gls"] / df_takim_latest.loc[mask_sh, "Sh"]) * 100

    if "SoT" in df_takim_latest.columns and "Gls" in df_takim_latest.columns:
        mask_sot = df_takim_latest["SoT"] > 0
        df_takim_latest.loc[mask_sot, "G_per_SoT"] = (df_takim_latest.loc[mask_sot, "Gls"] / df_takim_latest.loc[mask_sot, "SoT"]) * 100

    for col in ["Sezon_Sayisi", "Toplam_MP", "Toplam_Gls", "Gls_pm", "Toplam_Sh", "Toplam_SoT", "SoT_pct", "G_per_SoT", "Ort_Poss", "Toplam_GA"]:
        if col in df_coklu.columns:
            df_coklu[col] = _clean_numeric(df_coklu[col])

    data = {
        "maclar": df_maclar,
        "takim_latest": df_takim_latest,
        "coklu": df_coklu,
    }
    _cache["timestamp"] = now
    _cache["data"] = data
    return data


def poisson_prob(k: int, lam: float) -> float:
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return (lam ** k) * math.exp(-lam) / math.factorial(k)


def _venue_summary(m_cur: pd.DataFrame, team: str, venue: str) -> Dict[str, Any]:
    if m_cur.empty or "Ev_Sahibi" not in m_cur.columns or "Deplasman" not in m_cur.columns:
        sub = pd.DataFrame()
    elif venue == "home":
        sub = m_cur[m_cur["Ev_Sahibi"] == team]
    else:
        sub = m_cur[m_cur["Deplasman"] == team]

    if sub.empty:
        return {
            "mac": 0, "galibiyet": 0, "galibiyet_yuzde": 0.0,
            "beraberlik": 0, "beraberlik_yuzde": 0.0,
            "maglubiyet": 0, "maglubiyet_yuzde": 0.0,
            "atilan_gol": 0, "yenen_gol": 0,
            "gol_pm": 0.0, "yenen_gol_pm": 0.0, "son5": [],
        }

    ev_gol_s = _clean_numeric(sub["Ev_Gol"]) if "Ev_Gol" in sub.columns else pd.Series(0.0, index=sub.index)
    dep_gol_s = _clean_numeric(sub["Dep_Gol"]) if "Dep_Gol" in sub.columns else pd.Series(0.0, index=sub.index)

    if venue == "home":
        gf, ga, opponent_col = ev_gol_s, dep_gol_s, "Deplasman"
    else:
        gf, ga, opponent_col = dep_gol_s, ev_gol_s, "Ev_Sahibi"

    wins = int((gf > ga).sum())
    draws = int((gf == ga).sum())
    losses = int((gf < ga).sum())
    total = len(sub)
    gf_sum = float(gf.sum())
    ga_sum = float(ga.sum())

    son5: List[Dict[str, Any]] = []
    recent = sub.tail(5).iloc[::-1]
    for _, r in recent.iterrows():
        hg = _safe_int(r.get("Ev_Gol", 0))
        ag = _safe_int(r.get("Dep_Gol", 0))
        my_g = hg if venue == "home" else ag
        opp_g = ag if venue == "home" else hg
        son5.append({
            "tarih": str(r.get("Tarih", "")),
            "rakip": str(r.get(opponent_col, "")),
            "skor": f"{hg}-{ag}",
            "kazandi": my_g > opp_g,
            "berabere": my_g == opp_g,
        })

    return {
        "mac": total,
        "galibiyet": wins,
        "galibiyet_yuzde": round((wins / total) * 100, 1),
        "beraberlik": draws,
        "beraberlik_yuzde": round((draws / total) * 100, 1),
        "maglubiyet": losses,
        "maglubiyet_yuzde": round((losses / total) * 100, 1),
        "atilan_gol": int(round(gf_sum)),
        "yenen_gol": int(round(ga_sum)),
        "gol_pm": round(gf_sum / total, 2),
        "yenen_gol_pm": round(ga_sum / total, 2),
        "son5": son5,
    }


def _build_analysis_payload(lig: str, ev: str, dep: str, refresh: bool = False) -> Dict[str, Any]:
    data = load_sheets_data(force_refresh=refresh)
    df_maclar = data["maclar"]
    df_takim = data["takim_latest"]
    df_coklu = data["coklu"]

    ev_cur_df = df_takim[(df_takim["Lig"] == lig) & (df_takim["Takim"] == ev)]
    dep_cur_df = df_takim[(df_takim["Lig"] == lig) & (df_takim["Takim"] == dep)]
    if ev_cur_df.empty or dep_cur_df.empty:
        raise HTTPException(status_code=404, detail="Secilen takimlarin bu sezon istatistikleri bulunamadi.")

    ev_cur = ev_cur_df.iloc[0].to_dict()
    dep_cur = dep_cur_df.iloc[0].to_dict()

    ev_hist_df = df_coklu[(df_coklu["Lig"] == lig) & (df_coklu["Takim"] == ev)]
    dep_hist_df = df_coklu[(df_coklu["Lig"] == lig) & (df_coklu["Takim"] == dep)]
    ev_hist = ev_hist_df.iloc[0].to_dict() if not ev_hist_df.empty else {}
    dep_hist = dep_hist_df.iloc[0].to_dict() if not dep_hist_df.empty else {}

    son_sezon = str(ev_hist.get("Son_Sezon") or dep_hist.get("Son_Sezon") or "2026-2027")

    m_lig = df_maclar[df_maclar["Lig"] == lig] if "Lig" in df_maclar.columns else pd.DataFrame()
    m_cur = m_lig[m_lig["Sezon"] == son_sezon] if (not m_lig.empty and "Sezon" in m_lig.columns) else pd.DataFrame()

    ev_ic_saha = _venue_summary(m_cur, ev, "home")
    dep_dis_saha = _venue_summary(m_cur, dep, "away")

    ev_home_win_rate = (ev_ic_saha["galibiyet_yuzde"] / 100.0) if ev_ic_saha["mac"] > 0 else 0.5
    dep_away_win_rate = (dep_dis_saha["galibiyet_yuzde"] / 100.0) if dep_dis_saha["mac"] > 0 else 0.35

    ev_gls_pm = _safe_float(ev_cur.get("Gls_pm", 0))
    ev_ga_pm = _safe_float(ev_cur.get("GA_pm", 0))
    ev_sot_pct = _safe_float(ev_cur.get("SoT_pct", 33.0))
    ev_poss = _safe_float(ev_cur.get("Poss", 50.0))

    dep_gls_pm = _safe_float(dep_cur.get("Gls_pm", 0))
    dep_ga_pm = _safe_float(dep_cur.get("GA_pm", 0))
    dep_sot_pct = _safe_float(dep_cur.get("SoT_pct", 33.0))
    dep_poss = _safe_float(dep_cur.get("Poss", 50.0))

    ev_power = round(
        1500
        + (ev_gls_pm - ev_ga_pm) * 140
        + (ev_sot_pct - 33.0) * 6
        + (ev_poss - 50.0) * 4
        + ev_home_win_rate * 120,
        1,
    )
    dep_power = round(
        1500
        + (dep_gls_pm - dep_ga_pm) * 140
        + (dep_sot_pct - 33.0) * 6
        + (dep_poss - 50.0) * 4
        + dep_away_win_rate * 120,
        1,
    )

    ev_xg = round(max(0.25, (ev_gls_pm * 0.6 + dep_ga_pm * 0.4) * 1.08), 2)
    dep_xg = round(max(0.20, (dep_gls_pm * 0.6 + ev_ga_pm * 0.4) * 0.94), 2)
    bek_gol = round(ev_xg + dep_xg, 2)

    p_ms1 = p_ms0 = p_ms2 = p_over25 = p_btts = 0.0
    for i in range(8):
        for j in range(8):
            p = poisson_prob(i, ev_xg) * poisson_prob(j, dep_xg)
            if i > j:
                p_ms1 += p
            elif i == j:
                p_ms0 += p
            else:
                p_ms2 += p
            if i + j >= 3:
                p_over25 += p
            if i >= 1 and j >= 1:
                p_btts += p

    ev_o = round(p_ms1 * 100, 1)
    ber_o = round(p_ms0 * 100, 1)
    dep_o = round(p_ms2 * 100, 1)
    ust25_o = round(p_over25 * 100, 1)
    kg_o = round(p_btts * 100, 1)

    if ev_o >= dep_o and ev_o >= ber_o:
        tahmin_sonuc = f"{ev} Galibiyeti (MS 1)"
        guven = ev_o
    elif dep_o >= ev_o and dep_o >= ber_o:
        tahmin_sonuc = f"{dep} Galibiyeti (MS 2)"
        guven = dep_o
    else:
        tahmin_sonuc = "Beraberlik (MS 0)"
        guven = ber_o

    ev_g = ber_g = dep_g = 0
    h2h_list: List[Dict[str, Any]] = []
    if not m_lig.empty and "Ev_Sahibi" in m_lig.columns and "Deplasman" in m_lig.columns:
        h2h_df = m_lig[
            ((m_lig["Ev_Sahibi"] == ev) & (m_lig["Deplasman"] == dep))
            | ((m_lig["Ev_Sahibi"] == dep) & (m_lig["Deplasman"] == ev))
        ].tail(10).iloc[::-1]

        for _, r in h2h_df.iterrows():
            h_team = str(r.get("Ev_Sahibi", ""))
            a_team = str(r.get("Deplasman", ""))
            hg = _safe_int(r.get("Ev_Gol", 0))
            ag = _safe_int(r.get("Dep_Gol", 0))
            if hg > ag:
                winner = h_team
                sonuc_txt = f"{h_team} Kazandı"
            elif ag > hg:
                winner = a_team
                sonuc_txt = f"{a_team} Kazandı"
            else:
                winner = None
                sonuc_txt = "Beraberlik"

            if winner == ev:
                ev_g += 1
            elif winner == dep:
                dep_g += 1
            else:
                ber_g += 1

            h2h_list.append({
                "tarih": str(r.get("Tarih", "")),
                "sezon": str(r.get("Sezon", "")),
                "ev": h_team,
                "dep": a_team,
                "ev_gol": hg,
                "dep_gol": ag,
                "skor": f"{hg} - {ag}",
                "sonuc": sonuc_txt,
            })

    return {
        "ev": ev,
        "dep": dep,
        "lig": lig,
        "son_sezon": son_sezon,
        "veri_kaynagi": "Google E-Tablolar (CSV)",
        "guc_puanlari": {
            "ev": ev_power,
            "dep": dep_power,
            "ev_xg": ev_xg,
            "dep_xg": dep_xg,
            "toplam_xg": bek_gol,
            "ms1": ev_o,
            "ms0": ber_o,
            "ms2": dep_o,
            "ust25": ust25_o,
            "kg_var": kg_o,
        },
        "tahmin": {
            "sonuc": tahmin_sonuc,
            "guven": guven,
            "ev_o": ev_o,
            "ber_o": ber_o,
            "dep_o": dep_o,
            "bek_gol": bek_gol,
            "gol": f"2.5 Üst (%{ust25_o})" if ust25_o >= 50 else f"2.5 Alt (%{round(100 - ust25_o, 1)})",
            "btts": f"KG Var (%{kg_o})" if kg_o >= 50 else f"KG Yok (%{round(100 - kg_o, 1)})",
        },
        "h2h": h2h_list,
        "h2h_stats": {"ev_g": ev_g, "ber": ber_g, "dep_g": dep_g},
        "bu_sezon": {"ev": ev_cur, "dep": dep_cur},
        "ev_ic_saha": ev_ic_saha,
        "dep_dis_saha": dep_dis_saha,
        "gecmis_sezonlar": {"ev": ev_hist, "dep": dep_hist},
    }


@app.get("/api/health")
def health():
    return {"status": "ok", "keepalive_configured": bool(RENDER_EXTERNAL_URL), "cached_at": _cache["timestamp"]}


@app.get("/api/meta")
def get_meta(refresh: bool = False):
    data = load_sheets_data(force_refresh=refresh)
    df_coklu = data["coklu"]
    ligler = sorted(df_coklu["Lig"].dropna().unique().tolist())
    lig_takimlar = {}
    for lig in ligler:
        sub = df_coklu[df_coklu["Lig"] == lig]
        son_sezon = sorted(sub["Son_Sezon"].dropna().unique().tolist())[-1] if not sub.empty else ""
        aktif_takimlar = sorted(sub[sub["Son_Sezon"] == son_sezon]["Takim"].dropna().unique().tolist())
        lig_takimlar[lig] = {"son_sezon": son_sezon, "takimlar": aktif_takimlar}
    return {"ligler": ligler, "detay": lig_takimlar}


@app.get("/api/takimlar/{lig}")
def get_teams_by_league(lig: str, refresh: bool = False):
    meta = get_meta(refresh=refresh)
    detay = meta["detay"].get(lig)
    if not detay:
        return JSONResponse(status_code=404, content={"takimlar": []})
    return {"lig": lig, "son_sezon": detay["son_sezon"], "takimlar": detay["takimlar"]}


@app.get("/api/analyze")
def analyze_match(
    lig: str = Query(...),
    ev: str = Query(...),
    dep: str = Query(...),
    refresh: bool = False,
):
    try:
        return _build_analysis_payload(lig=lig, ev=ev, dep=dep, refresh=refresh)
    except HTTPException:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Analiz hatasi: {str(exc)}")


@app.get("/", response_class=HTMLResponse)
def index():
    return INDEX_HTML


@app.get("/analiz", response_class=HTMLResponse)
def analiz_get(
    lig: str = Query(""),
    ev: str = Query(""),
    dep: str = Query(""),
):
    lig = lig.strip()
    ev = ev.strip()
    dep = dep.strip()
    if not lig or not ev or not dep:
        return HTMLResponse(INDEX_HTML.replace("<!--ERROR-->", '<div class="error">Lütfen lig ve iki takım seçin.</div>'), status_code=400)
    if ev == dep:
        return HTMLResponse(INDEX_HTML.replace("<!--ERROR-->", '<div class="error">Aynı takımı seçemezsin!</div>'), status_code=400)
    try:
        payload = _build_analysis_payload(lig=lig, ev=ev, dep=dep, refresh=False)
        return render_sonuc_html(payload)
    except HTTPException as http_exc:
        return HTMLResponse(INDEX_HTML.replace("<!--ERROR-->", f'<div class="error">{http_exc.detail}</div>'), status_code=http_exc.status_code)
    except Exception as exc:
        traceback.print_exc()
        return HTMLResponse(
            INDEX_HTML.replace("<!--ERROR-->", f'<div class="error">Analiz sırasında hata oluştu: {str(exc)}</div>'),
            status_code=500,
        )


@app.post("/analiz")
def analiz_post_redirect(
    lig: str = Query(""),
    ev: str = Query(""),
    dep: str = Query(""),
):
    target = f"/analiz?lig={quote(lig)}&ev={quote(ev)}&dep={quote(dep)}"
    return RedirectResponse(url=target, status_code=303)


def render_sonuc_html(s: Dict[str, Any]) -> str:
    ev = s["ev"]
    dep = s["dep"]
    gp = s["guc_puanlari"]
    th = s["tahmin"]
    c1 = s["bu_sezon"]["ev"]
    c2 = s["bu_sezon"]["dep"]
    h1 = s["gecmis_sezonlar"]["ev"]
    h2 = s["gecmis_sezonlar"]["dep"]
    hs = s["ev_ic_saha"]
    as_ = s["dep_dis_saha"]
    h2h_stats = s["h2h_stats"]

    h2h_rows = ""
    for m in s["h2h"]:
        cls = "ber" if "Beraberlik" in m["sonuc"] else ("kazan" if ev in m["sonuc"] else "kayip")
        h2h_rows += f"<tr><td>{m['tarih']}</td><td>{m['ev']}</td><td><b>{m['ev_gol']}-{m['dep_gol']}</b></td><td>{m['dep']}</td><td class='{cls}'>{m['sonuc']}</td></tr>"

    hs_son5_html = "".join([
        f"<li><span>{m['tarih']} — {m['rakip']}</span><b class='{'kazan' if m['kazandi'] else ('ber' if m['berabere'] else 'kayip')}'>{m['skor']}</b></li>"
        for m in hs["son5"]
    ])
    as_son5_html = "".join([
        f"<li><span>{m['tarih']} — {m['rakip']}</span><b class='{'kazan' if m['kazandi'] else ('ber' if m['berabere'] else 'kayip')}'>{m['skor']}</b></li>"
        for m in as_["son5"]
    ])

    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>⚽ {ev} vs {dep} - Analiz</title>
    <style>
        * {{ box-sizing: border-box; }}
        body {{
            font-family: 'Segoe UI', sans-serif;
            background: linear-gradient(135deg, #1a1a2e, #16213e, #0f3460);
            color: #fff; min-height: 100vh; margin: 0; padding: 20px;
        }}
        .wrap {{ max-width: 900px; margin: 0 auto; }}
        .back {{ display: inline-block; color: #4CAF50; text-decoration: none; margin-bottom: 15px; font-weight: bold; }}
        .back:hover {{ text-decoration: underline; }}
        .header {{
            background: rgba(255,255,255,0.1); border-radius: 15px;
            padding: 20px; margin-bottom: 20px; text-align: center;
        }}
        .header h1 {{ margin: 0 0 8px 0; font-size: 1.6em; }}
        .header .lig {{ color: #aaa; font-size: 0.9em; }}
        .vs {{ color: #4CAF50; margin: 0 8px; }}
        .card {{
            background: rgba(255,255,255,0.08); border-radius: 15px;
            padding: 18px; margin-bottom: 18px;
            border-left: 4px solid #4CAF50;
        }}
        .card h2 {{
            margin: 0 0 14px 0; font-size: 1.1em;
            color: #4CAF50; border-bottom: 1px solid rgba(255,255,255,0.1);
            padding-bottom: 8px;
        }}
        table {{ width: 100%; border-collapse: collapse; font-size: 0.9em; }}
        th, td {{ padding: 8px 6px; text-align: center; }}
        th {{ color: #aaa; font-weight: normal; font-size: 0.85em; }}
        td {{ border-top: 1px solid rgba(255,255,255,0.06); }}
        .team {{ color: #4CAF50; font-weight: bold; }}
        .kazan {{ color: #4CAF50; }}
        .kayip {{ color: #ff6b6b; }}
        .ber {{ color: #ffb74d; }}
        .grid3 {{ display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 10px; margin-top: 10px; }}
        .stat-box {{
            background: rgba(0,0,0,0.2); border-radius: 10px;
            padding: 12px 8px; text-align: center;
        }}
        .stat-box .val {{ font-size: 1.35em; font-weight: bold; color: #4CAF50; }}
        .stat-box .lbl {{ font-size: 0.75em; color: #aaa; margin-top: 4px; }}
        .tahmin-buyuk {{
            background: linear-gradient(135deg, #4CAF50, #2E7D32);
            color: #fff; padding: 16px; border-radius: 12px;
            text-align: center; margin: 12px 0;
        }}
        .tahmin-buyuk .sonuc {{ font-size: 1.3em; font-weight: bold; }}
        .tahmin-buyuk .guven {{ font-size: 0.9em; margin-top: 4px; }}
        .bar-row {{ display: flex; align-items: center; margin: 6px 0; }}
        .bar-row .lbl {{ width: 100px; font-size: 0.85em; }}
        .bar-row .bar {{ flex: 1; height: 8px; background: rgba(255,255,255,0.1); border-radius: 4px; overflow: hidden; margin: 0 8px; }}
        .bar-row .bar span {{ display: block; height: 100%; background: #4CAF50; }}
        .bar-row .pct {{ width: 52px; text-align: right; font-size: 0.85em; }}
        .mac-list {{ font-size: 0.85em; padding-left: 0; }}
        .mac-list li {{ list-style: none; padding: 6px 0; border-top: 1px solid rgba(255,255,255,0.06); display: flex; justify-content: space-between; }}
        .footer {{ text-align: center; color: #666; font-size: 0.75em; margin-top: 25px; }}
        @media (max-width: 600px) {{
            body {{ padding: 12px; }}
            .header h1 {{ font-size: 1.2em; }}
            th, td {{ padding: 6px 3px; font-size: 0.8em; }}
            .card {{ padding: 14px; }}
            .grid3 {{ grid-template-columns: 1fr 1fr; }}
        }}
    </style>
</head>
<body>
<div class="wrap">
    <a class="back" href="/">← Yeni Analiz</a>

    <div class="header">
        <h1>
            <span class="team">{ev}</span>
            <span class="vs">vs</span>
            <span class="team">{dep}</span>
        </h1>
        <div class="lig">{s['lig']} · {s['son_sezon']} · {s['veri_kaynagi']}</div>
    </div>

    <div class="card">
        <h2>⚡ Güç Puanları &amp; Tahmin Özeti ({s['son_sezon']})</h2>
        <div class="grid3">
            <div class="stat-box"><div class="val">{gp['ev']}</div><div class="lbl">{ev} Güç Puanı</div></div>
            <div class="stat-box"><div class="val">{th['bek_gol']}</div><div class="lbl">Beklenen Gol (xG)</div></div>
            <div class="stat-box"><div class="val">{gp['dep']}</div><div class="lbl">{dep} Güç Puanı</div></div>
        </div>
        <div class="tahmin-buyuk">
            <div class="sonuc">{th['sonuc']}</div>
            <div class="guven">Güven: %{th['guven']}</div>
        </div>
        <div class="bar-row"><div class="lbl">{ev}</div><div class="bar"><span style="width:{th['ev_o']}%"></span></div><div class="pct">%{th['ev_o']}</div></div>
        <div class="bar-row"><div class="lbl">Beraberlik</div><div class="bar"><span style="width:{th['ber_o']}%"></span></div><div class="pct">%{th['ber_o']}</div></div>
        <div class="bar-row"><div class="lbl">{dep}</div><div class="bar"><span style="width:{th['dep_o']}%"></span></div><div class="pct">%{th['dep_o']}</div></div>
        <div class="grid3" style="margin-top:14px;">
            <div class="stat-box"><div class="val">{gp['ev_xg']} - {gp['dep_xg']}</div><div class="lbl">Takım xG</div></div>
            <div class="stat-box"><div class="val" style="font-size:0.95em;">{th['gol']}</div><div class="lbl">Gol Tahmini</div></div>
            <div class="stat-box"><div class="val" style="font-size:0.95em;">{th['btts']}</div><div class="lbl">Karşılıklı Gol</div></div>
        </div>
    </div>

    <div class="card">
        <h2>📊 Bu Sezon İstatistikleri ({s['son_sezon']})</h2>
        <table>
            <tr><th>İstatistik</th><th>{ev}</th><th>{dep}</th></tr>
            <tr><td>Maç (MP)</td><td>{_safe_int(c1.get('MP', 0))}</td><td>{_safe_int(c2.get('MP', 0))}</td></tr>
            <tr><td>Gol (Gls)</td><td>{_safe_int(c1.get('Gls', 0))}</td><td>{_safe_int(c2.get('Gls', 0))}</td></tr>
            <tr><td>Asist (Ast)</td><td>{_safe_int(c1.get('Ast', 0))}</td><td>{_safe_int(c2.get('Ast', 0))}</td></tr>
            <tr><td>Yediği Gol</td><td>{_safe_int(c1.get('Keeper_GA', 0))}</td><td>{_safe_int(c2.get('Keeper_GA', 0))}</td></tr>
            <tr><td>Maç Başı Gol</td><td>{_safe_float(c1.get('Gls_pm', 0)):.2f}</td><td>{_safe_float(c2.get('Gls_pm', 0)):.2f}</td></tr>
            <tr><td>Şut (Sh)</td><td>{_safe_int(c1.get('Sh', 0))}</td><td>{_safe_int(c2.get('Sh', 0))}</td></tr>
            <tr><td>İsabetli Şut (SoT)</td><td>{_safe_int(c1.get('SoT', 0))}</td><td>{_safe_int(c2.get('SoT', 0))}</td></tr>
            <tr><td>İsabet %</td><td>%{_safe_float(c1.get('SoT_pct', 0)):.1f}</td><td>%{_safe_float(c2.get('SoT_pct', 0)):.1f}</td></tr>
            <tr><td>Gol/Şut %</td><td>%{_safe_float(c1.get('G_per_Sh', 0)):.1f}</td><td>%{_safe_float(c2.get('G_per_Sh', 0)):.1f}</td></tr>
            <tr><td>Posesyon %</td><td>%{_safe_float(c1.get('Poss', 0)):.1f}</td><td>%{_safe_float(c2.get('Poss', 0)):.1f}</td></tr>
            <tr><td>Sarı Kart</td><td>{_safe_int(c1.get('CrdY', 0))}</td><td>{_safe_int(c2.get('CrdY', 0))}</td></tr>
            <tr><td>Kırmızı Kart</td><td>{_safe_int(c1.get('CrdR', 0))}</td><td>{_safe_int(c2.get('CrdR', 0))}</td></tr>
        </table>
    </div>

    <div class="card">
        <h2>🏟️ Saha Bazlı Performans ({s['son_sezon']})</h2>
        <table>
            <tr><th>İstatistik</th><th>{ev} (İç Saha)</th><th>{dep} (Deplasman)</th></tr>
            <tr><td>Maç</td><td>{hs['mac']}</td><td>{as_['mac']}</td></tr>
            <tr><td>Galibiyet</td><td>{hs['galibiyet']} (%{hs['galibiyet_yuzde']})</td><td>{as_['galibiyet']} (%{as_['galibiyet_yuzde']})</td></tr>
            <tr><td>Beraberlik</td><td>{hs['beraberlik']} (%{hs['beraberlik_yuzde']})</td><td>{as_['beraberlik']} (%{as_['beraberlik_yuzde']})</td></tr>
            <tr><td>Mağlubiyet</td><td>{hs['maglubiyet']} (%{hs['maglubiyet_yuzde']})</td><td>{as_['maglubiyet']} (%{as_['maglubiyet_yuzde']})</td></tr>
            <tr><td>Atılan Gol</td><td>{hs['atilan_gol']}</td><td>{as_['atilan_gol']}</td></tr>
            <tr><td>Yenen Gol</td><td>{hs['yenen_gol']}</td><td>{as_['yenen_gol']}</td></tr>
            <tr><td>Maç Başı Gol</td><td>{hs['gol_pm']}</td><td>{as_['gol_pm']}</td></tr>
            <tr><td>Maç Başı Yenen</td><td>{hs['yenen_gol_pm']}</td><td>{as_['yenen_gol_pm']}</td></tr>
        </table>

        {f'<h3 style="margin:16px 0 6px 0;font-size:0.95em;color:#aaa;">{ev} - Son {len(hs["son5"])} İç Saha</h3><ul class="mac-list">{hs_son5_html}</ul>' if hs_son5_html else ''}
        {f'<h3 style="margin:16px 0 6px 0;font-size:0.95em;color:#aaa;">{dep} - Son {len(as_["son5"])} Deplasman</h3><ul class="mac-list">{as_son5_html}</ul>' if as_son5_html else ''}
    </div>

    <div class="card">
        <h2>📊 Genel İstatistikler (Bütün Sezonlara Göre)</h2>
        <table>
            <tr><th>İstatistik</th><th>{ev} ({_safe_int(h1.get('Sezon_Sayisi', 0))} sezon)</th><th>{dep} ({_safe_int(h2.get('Sezon_Sayisi', 0))} sezon)</th></tr>
            <tr><td>Toplam Maç</td><td>{_safe_int(h1.get('Toplam_MP', 0))}</td><td>{_safe_int(h2.get('Toplam_MP', 0))}</td></tr>
            <tr><td>Toplam Gol</td><td>{_safe_int(h1.get('Toplam_Gls', 0))}</td><td>{_safe_int(h2.get('Toplam_Gls', 0))}</td></tr>
            <tr><td>Toplam Yenen</td><td>{_safe_int(h1.get('Toplam_GA', 0))}</td><td>{_safe_int(h2.get('Toplam_GA', 0))}</td></tr>
            <tr><td>Toplam Şut</td><td>{_safe_int(h1.get('Toplam_Sh', 0))}</td><td>{_safe_int(h2.get('Toplam_Sh', 0))}</td></tr>
            <tr><td>Toplam İsabet</td><td>{_safe_int(h1.get('Toplam_SoT', 0))}</td><td>{_safe_int(h2.get('Toplam_SoT', 0))}</td></tr>
            <tr><td>Maç Başı Gol</td><td>{_safe_float(h1.get('Gls_pm', 0)):.2f}</td><td>{_safe_float(h2.get('Gls_pm', 0)):.2f}</td></tr>
            <tr><td>İsabet %</td><td>%{_safe_float(h1.get('SoT_pct', 0)):.1f}</td><td>%{_safe_float(h2.get('SoT_pct', 0)):.1f}</td></tr>
            <tr><td>Posesyon %</td><td>%{_safe_float(h1.get('Ort_Poss', 0)):.1f}</td><td>%{_safe_float(h2.get('Ort_Poss', 0)):.1f}</td></tr>
            <tr><td>Sezon Aralığı</td><td>{h1.get('Ilk_Sezon', '-')} → {h1.get('Son_Sezon', '-')}</td><td>{h2.get('Ilk_Sezon', '-')} → {h2.get('Son_Sezon', '-')}</td></tr>
        </table>
    </div>

    <div class="card">
        <h2>🤝 İkili Rekabet (H2H)</h2>
        <div class="grid3">
            <div class="stat-box"><div class="val">{h2h_stats['ev_g']}</div><div class="lbl">{ev} galibiyet</div></div>
            <div class="stat-box"><div class="val">{h2h_stats['ber']}</div><div class="lbl">Beraberlik</div></div>
            <div class="stat-box"><div class="val">{h2h_stats['dep_g']}</div><div class="lbl">{dep} galibiyet</div></div>
        </div>
        <table style="margin-top:14px;">
            <tr><th>Tarih</th><th>Ev</th><th>Skor</th><th>Deplasman</th><th>Sonuç</th></tr>
            {h2h_rows if h2h_rows else '<tr><td colspan="5">Kayıtlı maç bulunamadı.</td></tr>'}
        </table>
    </div>

    <div class="footer">Veri Kaynağı: {s['veri_kaynagi']}</div>
</div>
</body>
</html>"""


INDEX_HTML = """<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=5.0, user-scalable=yes">
    <title>⚽ Futbol Analiz</title>
    <style>
        * { box-sizing: border-box; }
        body {
            font-family: 'Segoe UI', sans-serif;
            background: linear-gradient(135deg, #1a1a2e, #16213e, #0f3460);
            color: #fff; min-height: 100vh; margin: 0; padding: 20px;
            display: flex; justify-content: center; align-items: center;
        }
        .container {
            background: rgba(255,255,255,0.1); backdrop-filter: blur(10px);
            border-radius: 20px; padding: 40px; max-width: 500px;
            width: 100%; box-shadow: 0 8px 32px rgba(0,0,0,0.5);
        }
        h1 { text-align: center; font-size: 2.2em; margin: 0 0 10px 0; }
        h1 span { color: #4CAF50; }
        .subtitle { text-align: center; color: #aaa; margin-bottom: 25px; font-size: 0.9em; }
        .form-group { margin-bottom: 18px; }
        label { display: block; margin-bottom: 6px; font-weight: bold; color: #ddd; font-size: 0.95em; }
        select {
            width: 100%; padding: 12px 15px; border: none; border-radius: 10px;
            background: rgba(255,255,255,0.15); color: #fff; font-size: 1em;
            cursor: pointer;
        }
        select:focus { outline: none; box-shadow: 0 0 0 2px #4CAF50; }
        select option { background: #1a1a2e; color: #fff; }
        button {
            width: 100%; padding: 14px; border: none; border-radius: 10px;
            background: linear-gradient(135deg, #4CAF50, #2E7D32);
            color: #fff; font-size: 1.15em; font-weight: bold;
            cursor: pointer; margin-top: 10px;
        }
        button:hover { transform: scale(1.02); }
        .error {
            background: rgba(255,0,0,0.2); border: 1px solid #ff4444;
            padding: 10px; border-radius: 10px; margin-top: 15px; color: #ff6b6b;
            text-align: center;
        }
        .footer { text-align: center; color: #666; font-size: 0.8em; margin-top: 20px; }

        @media (max-width: 768px) {
            body { padding: 12px; align-items: flex-start; padding-top: 20px; }
            .container { padding: 25px 20px; border-radius: 15px; max-width: 100%; }
            h1 { font-size: 1.8em; }
            .subtitle { font-size: 0.85em; margin-bottom: 20px; }
            label { font-size: 1em; margin-bottom: 8px; }
            select { font-size: 16px; padding: 14px 15px; }
            button { font-size: 1.2em; padding: 16px; margin-top: 15px; }
            .form-group { margin-bottom: 15px; }
        }
    </style>
</head>
<body>
    <div class="container">
        <h1>⚽ <span>Futbol</span> Analiz</h1>
        <p class="subtitle">Lig ve takımları seç, detaylı analiz yap</p>

        <form method="GET" action="/analiz" id="analizForm">
            <div class="form-group">
                <label>🏆 Lig</label>
                <select name="lig" id="ligSec" required>
                    <option value="">-- Lig Seç --</option>
                </select>
            </div>

            <div class="form-group">
                <label>🏠 Ev Sahibi</label>
                <select name="ev" id="evSec" required disabled>
                    <option value="">-- Önce lig seç --</option>
                </select>
            </div>

            <div class="form-group">
                <label>✈️ Deplasman</label>
                <select name="dep" id="depSec" required disabled>
                    <option value="">-- Önce lig seç --</option>
                </select>
            </div>

            <button type="submit">🔍 Analiz Et</button>
        </form>

        <!--ERROR-->

        <div class="footer">
            📊 Çoklu lig, güncel sezon &amp; geçmiş maç analizi
        </div>
    </div>

    <script>
        const ligSec = document.getElementById('ligSec');
        const evSec = document.getElementById('evSec');
        const depSec = document.getElementById('depSec');

        async function loadLigler() {
            const res = await fetch('/api/meta');
            if (!res.ok) return;
            const data = await res.json();
            ligSec.innerHTML = '<option value="">-- Lig Seç --</option>';
            (data.ligler || []).forEach(l => {
                ligSec.innerHTML += `<option value="${l}">${l}</option>`;
            });
            if ((data.ligler || []).includes('Süper Lig')) {
                ligSec.value = 'Süper Lig';
                ligSec.dispatchEvent(new Event('change'));
            }
        }

        ligSec.addEventListener('change', async function() {
            const lig = this.value;
            if (!lig) {
                evSec.disabled = depSec.disabled = true;
                evSec.innerHTML = depSec.innerHTML = '<option value="">-- Önce lig seç --</option>';
                return;
            }
            const res = await fetch(`/api/takimlar/${encodeURIComponent(lig)}`);
            const data = await res.json();
            evSec.innerHTML = depSec.innerHTML = '<option value="">-- Takım Seç --</option>';
            (data.takimlar || []).forEach(t => {
                evSec.innerHTML += `<option value="${t}">${t}</option>`;
                depSec.innerHTML += `<option value="${t}">${t}</option>`;
            });
            evSec.disabled = depSec.disabled = false;
        });

        document.getElementById('analizForm').addEventListener('submit', function(e) {
            if (evSec.value && evSec.value === depSec.value) {
                e.preventDefault();
                alert('Aynı takımı seçemezsin!');
            }
        });

        loadLigler();
    </script>
</body>
</html>
"""