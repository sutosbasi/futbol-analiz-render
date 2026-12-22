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

app = FastAPI(title="Futbol Analiz ve Tahmin Sistemi", version="3.2.0")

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


# Takim isimlerini kanonik tek bir ad altinda birlestirme eslemeleri
TEAM_ALIASES: Dict[str, str] = {
    "gaziantep": "Gaziantep FK",
    "gaziantep fk": "Gaziantep FK",
    "gaziantep futbol kulübü": "Gaziantep FK",
    "gaziantep bb": "Gaziantep FK",
    "gaziantepspor": "Gaziantep FK",
    "besiktas jk": "Beşiktaş",
    "beşiktaş jk": "Beşiktaş",
    "fenerbahce": "Fenerbahçe",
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


def canonical_team_name(name: Any) -> str:
    raw = "" if name is None else str(name).strip()
    if not raw or raw.lower() == "nan":
        return ""
    key = " ".join(raw.lower().split())
    return TEAM_ALIASES.get(key, raw)


def _normalize_team_columns(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return df
    for col in ("Takim", "Ev_Sahibi", "Deplasman"):
        if col in df.columns:
            df[col] = df[col].apply(canonical_team_name)
    return df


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

    df_maclar = _normalize_team_columns(df_maclar)
    df_takim = _normalize_team_columns(df_takim)
    df_coklu = _normalize_team_columns(df_coklu)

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
            "gol_pm": 0.0, "yenen_gol_pm": 0.0, "maclar": [],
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

    maclar_list: List[Dict[str, Any]] = []
    ordered = sub.iloc[::-1]
    for _, r in ordered.iterrows():
        hg = _safe_int(r.get("Ev_Gol", 0))
        ag = _safe_int(r.get("Dep_Gol", 0))
        my_g = hg if venue == "home" else ag
        opp_g = ag if venue == "home" else hg
        maclar_list.append({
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
        "maclar": maclar_list,
    }


def _build_analysis_payload(lig: str, ev: str, dep: str, refresh: bool = False) -> Dict[str, Any]:
    ev = canonical_team_name(ev)
    dep = canonical_team_name(dep)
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

    def _has_played_score(row: Any) -> bool:
        ev_raw = "" if row.get("Ev_Gol") is None else str(row.get("Ev_Gol")).strip()
        dep_raw = "" if row.get("Dep_Gol") is None else str(row.get("Dep_Gol")).strip()
        if not ev_raw or not dep_raw:
            return False
        if ev_raw.lower() in ("nan", "none", "-", "—") or dep_raw.lower() in ("nan", "none", "-", "—"):
            return False
        ev_num = pd.to_numeric(ev_raw.replace(",", "."), errors="coerce")
        dep_num = pd.to_numeric(dep_raw.replace(",", "."), errors="coerce")
        return not (pd.isna(ev_num) or pd.isna(dep_num))

    ev_g = ber_g = dep_g = 0
    h2h_list: List[Dict[str, Any]] = []
    if not m_lig.empty and "Ev_Sahibi" in m_lig.columns and "Deplasman" in m_lig.columns:
        h2h_df = m_lig[
            ((m_lig["Ev_Sahibi"] == ev) & (m_lig["Deplasman"] == dep))
            | ((m_lig["Ev_Sahibi"] == dep) & (m_lig["Deplasman"] == ev))
        ].iloc[::-1]

        for _, r in h2h_df.iterrows():
            if not _has_played_score(r):
                continue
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
    ev = canonical_team_name(ev)
    dep = canonical_team_name(dep)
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


def _comparison_row(label: str, ev_val: float, dep_val: float, fmt: str = "num", suffix: str = "") -> str:
    total = abs(ev_val) + abs(dep_val)
    ev_pct = round((abs(ev_val) / total) * 100, 1) if total > 0 else 50.0
    dep_pct = round(100.0 - ev_pct, 1) if total > 0 else 50.0

    if fmt == "int":
        ev_str = f"{int(round(ev_val))}{suffix}"
        dep_str = f"{int(round(dep_val))}{suffix}"
    elif fmt == "pct1":
        ev_str = f"%{ev_val:.1f}"
        dep_str = f"%{dep_val:.1f}"
    else:
        ev_str = f"{ev_val:.2f}{suffix}"
        dep_str = f"{dep_val:.2f}{suffix}"

    ev_lead = " lead" if ev_val > dep_val else ""
    dep_lead = " lead" if dep_val > ev_val else ""

    return f"""
    <div class="cmp-row">
        <div class="cmp-top">
            <span class="cmp-val ev{ev_lead}">{ev_str}</span>
            <span class="cmp-lbl">{label}</span>
            <span class="cmp-val dep{dep_lead}">{dep_str}</span>
        </div>
        <div class="cmp-bar">
            <div class="cmp-fill-ev" style="width:{ev_pct}%"></div>
            <div class="cmp-fill-dep" style="width:{dep_pct}%"></div>
        </div>
    </div>"""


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

    ev_all_html = "".join([
        f"<div class='match-chip {'win' if m['kazandi'] else ('draw' if m['berabere'] else 'loss')}'>"
        f"<span class='m-opp'>{m['rakip']}</span>"
        f"<span class='m-score'>{m['skor']}</span>"
        f"<span class='m-date'>{m['tarih']}</span>"
        f"</div>"
        for m in hs["maclar"]
    ])

    dep_all_html = "".join([
        f"<div class='match-chip {'win' if m['kazandi'] else ('draw' if m['berabere'] else 'loss')}'>"
        f"<span class='m-opp'>{m['rakip']}</span>"
        f"<span class='m-score'>{m['skor']}</span>"
        f"<span class='m-date'>{m['tarih']}</span>"
        f"</div>"
        for m in as_["maclar"]
    ])

    def _winner_badge(v1: float, v2: float, t1: str, t2: str) -> str:
        if abs(v1 - v2) < 1e-9:
            return "<span class='tag-eq'>Eşit</span>"
        if v1 > v2:
            return f"<span class='tag-ev'>{t1}</span>"
        return f"<span class='tag-dep'>{t2}</span>"

    def _stat_tr(name: str, v1_txt: str, v2_txt: str, n1: float, n2: float, hi1: str = "", hi2: str = "") -> str:
        w = _winner_badge(n1, n2, ev, dep)
        c_ev = f" class='{hi1}'" if hi1 else ""
        c_dep = f" class='{hi2}'" if hi2 else ""
        return f"<tr><td class='m-name'>{name}</td><td{c_ev}>{v1_txt}</td><td{c_dep}>{v2_txt}</td><td>{w}</td></tr>"

    c1_mp, c2_mp = _safe_float(c1.get("MP", 0)), _safe_float(c2.get("MP", 0))
    c1_gls, c2_gls = _safe_float(c1.get("Gls", 0)), _safe_float(c2.get("Gls", 0))
    c1_ast, c2_ast = _safe_float(c1.get("Ast", 0)), _safe_float(c2.get("Ast", 0))
    c1_ga, c2_ga = _safe_float(c1.get("Keeper_GA", 0)), _safe_float(c2.get("Keeper_GA", 0))
    c1_glspm, c2_glspm = _safe_float(c1.get("Gls_pm", 0)), _safe_float(c2.get("Gls_pm", 0))
    c1_sh, c2_sh = _safe_float(c1.get("Sh", 0)), _safe_float(c2.get("Sh", 0))
    c1_sot, c2_sot = _safe_float(c1.get("SoT", 0)), _safe_float(c2.get("SoT", 0))
    c1_sotp, c2_sotp = _safe_float(c1.get("SoT_pct", 0)), _safe_float(c2.get("SoT_pct", 0))
    c1_gps, c2_gps = _safe_float(c1.get("G_per_Sh", 0)), _safe_float(c2.get("G_per_Sh", 0))
    c1_poss, c2_poss = _safe_float(c1.get("Poss", 0)), _safe_float(c2.get("Poss", 0))
    c1_crdy, c2_crdy = _safe_float(c1.get("CrdY", 0)), _safe_float(c2.get("CrdY", 0))
    c1_crdr, c2_crdr = _safe_float(c1.get("CrdR", 0)), _safe_float(c2.get("CrdR", 0))

    sezon_table_rows = "".join([
        _stat_tr("Maç (MP)", str(int(round(c1_mp))), str(int(round(c2_mp))), c1_mp, c2_mp),
        _stat_tr("Atılan Gol", f"<b>{int(round(c1_gls))}</b>", f"<b>{int(round(c2_gls))}</b>", c1_gls, c2_gls),
        _stat_tr("Asist", str(int(round(c1_ast))), str(int(round(c2_ast))), c1_ast, c2_ast),
        _stat_tr("Yenilen Gol", str(int(round(c1_ga))), str(int(round(c2_ga))), -c1_ga, -c2_ga),
        _stat_tr("Maç Başı Gol", f"{c1_glspm:.2f}", f"{c2_glspm:.2f}", c1_glspm, c2_glspm),
        _stat_tr("Toplam Şut", str(int(round(c1_sh))), str(int(round(c2_sh))), c1_sh, c2_sh),
        _stat_tr("İsabetli Şut", str(int(round(c1_sot))), str(int(round(c2_sot))), c1_sot, c2_sot),
        _stat_tr("Şut İsabet %", f"%{c1_sotp:.1f}", f"%{c2_sotp:.1f}", c1_sotp, c2_sotp),
        _stat_tr("Gol / Şut %", f"%{c1_gps:.1f}", f"%{c2_gps:.1f}", c1_gps, c2_gps, "hi-ev", "hi-dep"),
        _stat_tr("Topa Sahip Olma", f"%{c1_poss:.1f}", f"%{c2_poss:.1f}", c1_poss, c2_poss),
        _stat_tr("Sarı Kart", str(int(round(c1_crdy))), str(int(round(c2_crdy))), -c1_crdy, -c2_crdy),
        _stat_tr("Kırmızı Kart", str(int(round(c1_crdr))), str(int(round(c2_crdr))), -c1_crdr, -c2_crdr),
    ])

    h1_mp, h2_mp = _safe_float(h1.get("Toplam_MP", 0)), _safe_float(h2.get("Toplam_MP", 0))
    h1_gls, h2_gls = _safe_float(h1.get("Toplam_Gls", 0)), _safe_float(h2.get("Toplam_Gls", 0))
    h1_ga, h2_ga = _safe_float(h1.get("Toplam_GA", 0)), _safe_float(h2.get("Toplam_GA", 0))
    h1_sh, h2_sh = _safe_float(h1.get("Toplam_Sh", 0)), _safe_float(h2.get("Toplam_Sh", 0))
    h1_sot, h2_sot = _safe_float(h1.get("Toplam_SoT", 0)), _safe_float(h2.get("Toplam_SoT", 0))
    h1_glspm, h2_glspm = _safe_float(h1.get("Gls_pm", 0)), _safe_float(h2.get("Gls_pm", 0))
    h1_sotp, h2_sotp = _safe_float(h1.get("SoT_pct", 0)), _safe_float(h2.get("SoT_pct", 0))
    h1_poss, h2_poss = _safe_float(h1.get("Ort_Poss", 0)), _safe_float(h2.get("Ort_Poss", 0))

    genel_table_rows = "".join([
        _stat_tr("Toplam Maç", str(int(round(h1_mp))), str(int(round(h2_mp))), h1_mp, h2_mp),
        _stat_tr("Toplam Gol", f"<b>{int(round(h1_gls))}</b>", f"<b>{int(round(h2_gls))}</b>", h1_gls, h2_gls),
        _stat_tr("Toplam Yenilen", str(int(round(h1_ga))), str(int(round(h2_ga))), -h1_ga, -h2_ga),
        _stat_tr("Toplam Şut", str(int(round(h1_sh))), str(int(round(h2_sh))), h1_sh, h2_sh),
        _stat_tr("Toplam İsabet", str(int(round(h1_sot))), str(int(round(h2_sot))), h1_sot, h2_sot),
        _stat_tr("Maç Başı Gol", f"{h1_glspm:.2f}", f"{h2_glspm:.2f}", h1_glspm, h2_glspm),
        _stat_tr("Şut İsabet %", f"%{h1_sotp:.1f}", f"%{h2_sotp:.1f}", h1_sotp, h2_sotp),
        _stat_tr("Ort. Topa Sahip Olma", f"%{h1_poss:.1f}", f"%{h2_poss:.1f}", h1_poss, h2_poss, "hi-ev", "hi-dep"),
    ])

    ev_o_f = max(0.0, float(th["ev_o"]))
    ber_o_f = max(0.0, float(th["ber_o"]))
    dep_o_f = max(0.0, float(th["dep_o"]))
    tot_o = ev_o_f + ber_o_f + dep_o_f
    if tot_o > 0:
        ev_w = round((ev_o_f / tot_o) * 100, 2)
        ber_w = round((ber_o_f / tot_o) * 100, 2)
        dep_w = round(max(0.0, 100.0 - ev_w - ber_w), 2)
    else:
        ev_w = ber_w = dep_w = 33.33

    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>⚽ {ev} vs {dep} - Analiz</title>
    <style>
        :root {{
            --bg-dark: #0f172a;
            --surface: rgba(255, 255, 255, 0.06);
            --surface-2: rgba(15, 23, 42, 0.65);
            --border: rgba(255, 255, 255, 0.12);
            --text: #f8fafc;
            --muted: #94a3b8;
            --ev: #4CAF50;
            --dep: #FF5722;
            --dep-soft: #FF9800;
            --draw: #FFC107;
            --loss: #ff5252;
        }}
        * {{ box-sizing: border-box; }}
        body {{
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
            background: linear-gradient(135deg, #1a1a2e, #16213e, #0f3460);
            color: var(--text);
            min-height: 100vh;
            margin: 0;
            padding: 20px 14px 38px;
            line-height: 1.45;
        }}
        .container {{ max-width: 1000px; margin: 0 auto; }}
        .header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 22px;
            padding-bottom: 14px;
            border-bottom: 1px solid var(--border);
            gap: 10px;
            flex-wrap: wrap;
        }}
        .header h1 {{ margin: 0; font-size: 1.55rem; }}
        .header h1 span {{ color: var(--ev); }}
        .back-btn {{
            background: rgba(255, 255, 255, 0.1);
            color: #fff;
            padding: 9px 18px;
            border-radius: 10px;
            text-decoration: none;
            font-weight: 600;
            font-size: 0.92rem;
            border: 1px solid var(--border);
            transition: 0.25s;
        }}
        .back-btn:hover {{ background: rgba(255, 255, 255, 0.2); }}

        .match-title {{
            text-align: center;
            font-size: 1.95rem;
            font-weight: 700;
            margin: 14px 0 6px;
        }}
        .match-title .ev-n {{ color: #66bb6a; }}
        .match-title .dep-n {{ color: #ff7043; }}
        .match-title .vs {{ color: var(--draw); margin: 0 12px; font-size: 0.85em; }}
        .lig-badge {{
            text-align: center;
            color: #66bb6a;
            font-weight: 700;
            margin-bottom: 24px;
            font-size: 1.15rem;
            letter-spacing: 0.4px;
        }}

        .tahmin-box {{
            background: linear-gradient(145deg, rgba(76, 175, 80, 0.18), rgba(15, 23, 42, 0.55));
            border: 2px solid rgba(76, 175, 80, 0.75);
            border-radius: 18px;
            padding: 22px 18px;
            text-align: center;
            margin-bottom: 22px;
            box-shadow: 0 10px 28px rgba(0, 0, 0, 0.28);
        }}
        .tahmin-box h3 {{
            color: #81c784;
            margin: 0 0 8px;
            font-size: 1rem;
            letter-spacing: 0.5px;
        }}
        .tahmin-ana {{ font-size: 1.65rem; margin: 8px 0; font-weight: 800; color: #fff; }}
        .tahmin-guven {{ font-size: 1.05rem; color: var(--draw); font-weight: 700; margin-bottom: 14px; }}

        .bar-labels {{
            display: flex;
            font-size: 0.95rem;
            font-weight: 700;
            margin-top: 12px;
            margin-bottom: 6px;
        }}
        .bar-labels .label-ev {{ color: #66bb6a; width: {ev_w}%; text-align: center; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
        .bar-labels .label-ber {{ color: var(--draw); width: {ber_w}%; text-align: center; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
        .bar-labels .label-dep {{ color: #ff7043; width: {dep_w}%; text-align: center; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}

        .olasilik-bar {{
            display: flex;
            height: 36px;
            border-radius: 14px;
            overflow: hidden;
            margin: 0 0 16px;
            font-weight: 800;
            font-size: 0.92rem;
            box-shadow: inset 0 0 0 1px rgba(255,255,255,0.12);
        }}
        .olasilik-bar > div {{
            display: flex;
            align-items: center;
            justify-content: center;
            white-space: nowrap;
            overflow: hidden;
        }}

        .tahmin-ek {{ margin-top: 10px; font-size: 0.95rem; }}
        .tahmin-ek span {{
            display: inline-block;
            background: rgba(76, 175, 80, 0.22);
            border: 1px solid rgba(129, 199, 132, 0.35);
            padding: 8px 14px;
            border-radius: 20px;
            margin: 4px;
            font-weight: 600;
        }}

        .cards {{
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 14px;
            margin-bottom: 22px;
        }}
        .card {{
            background: var(--surface);
            border-radius: 16px;
            padding: 18px 14px;
            text-align: center;
            border: 1px solid var(--border);
        }}
        .card .number {{ font-size: 1.75rem; font-weight: 800; color: #66bb6a; font-variant-numeric: tabular-nums; }}
        .card .number.orange {{ color: #ff7043; }}
        .card .number.gold {{ color: var(--draw); }}
        .card .label {{ color: #cbd5e1; font-size: 0.86rem; margin-top: 5px; }}

        .section {{
            background: var(--surface);
            border-radius: 16px;
            padding: 20px 18px;
            margin-bottom: 20px;
            border: 1px solid var(--border);
        }}
        .section h2 {{
            margin: 0 0 14px;
            color: #66bb6a;
            font-size: 1.15rem;
            border-bottom: 1px solid var(--border);
            padding-bottom: 10px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 8px;
        }}
        .sec-note {{ font-size: 0.8rem; color: var(--muted); font-weight: 500; }}

        table {{ width: 100%; border-collapse: collapse; margin-top: 8px; }}
        th, td {{
            padding: 10px 8px;
            text-align: center;
            border-bottom: 1px solid rgba(255, 255, 255, 0.07);
            font-variant-numeric: tabular-nums;
        }}
        th {{
            color: #81c784;
            font-size: 0.86rem;
            font-weight: 700;
            background: rgba(15, 23, 42, 0.45);
        }}
        th:first-child, td.m-name {{ text-align: left; color: #e2e8f0; font-weight: 500; }}
        td {{ font-size: 0.93rem; }}
        tr:nth-child(even) td {{ background: rgba(255, 255, 255, 0.02); }}
        tr:hover td {{ background: rgba(255, 255, 255, 0.06); }}
        .hi-ev {{ color: #66bb6a; font-weight: 700; }}
        .hi-dep {{ color: #ff7043; font-weight: 700; }}
        .tag-ev {{
            display: inline-block;
            background: rgba(76, 175, 80, 0.22);
            color: #81c784;
            border: 1px solid rgba(76, 175, 80, 0.4);
            padding: 3px 9px;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 700;
        }}
        .tag-dep {{
            display: inline-block;
            background: rgba(255, 87, 34, 0.22);
            color: #ff8a65;
            border: 1px solid rgba(255, 87, 34, 0.4);
            padding: 3px 9px;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 700;
        }}
        .tag-eq {{
            display: inline-block;
            background: rgba(148, 163, 184, 0.16);
            color: #cbd5e1;
            padding: 3px 9px;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
        }}
        .kazan {{ color: #66bb6a; font-weight: 700; }}
        .kayip {{ color: #ff6b6b; font-weight: 700; }}
        .ber {{ color: #ffd54f; font-weight: 700; }}

        .venue-grid {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 16px;
            margin-top: 12px;
        }}
        .venue-col {{
            background: var(--surface-2);
            border: 1px solid var(--border);
            border-radius: 14px;
            padding: 14px;
        }}
        .venue-title {{
            font-weight: 700;
            font-size: 0.98rem;
            padding-bottom: 8px;
            margin-bottom: 10px;
            border-bottom: 1px solid var(--border);
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 6px;
        }}
        .venue-title.ev {{ color: #66bb6a; }}
        .venue-title.dep {{ color: #ff7043; }}
        .venue-mini {{
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 6px;
            margin-bottom: 10px;
            text-align: center;
        }}
        .venue-mini div {{
            background: rgba(255, 255, 255, 0.05);
            border-radius: 8px;
            padding: 7px 4px;
            font-size: 0.78rem;
        }}
        .venue-mini strong {{ display: block; font-size: 1rem; color: #fff; }}
        .venue-avg {{
            font-size: 0.82rem;
            color: #cbd5e1;
            margin-bottom: 10px;
            display: flex;
            justify-content: space-between;
            gap: 6px;
            flex-wrap: wrap;
        }}
        .matches-stack {{
            display: flex;
            flex-direction: column;
            gap: 6px;
            max-height: 380px;
            overflow-y: auto;
            padding-right: 2px;
        }}
        .match-chip {{
            display: flex;
            flex-direction: column;
            background: rgba(255, 255, 255, 0.04);
            border-left: 3px solid var(--muted);
            border-radius: 9px;
            padding: 8px 10px;
        }}
        .match-chip.win {{ border-left-color: #66bb6a; }}
        .match-chip.draw {{ border-left-color: #ffd54f; }}
        .match-chip.loss {{ border-left-color: #ff6b6b; }}
        .match-chip .m-opp {{ font-size: 0.86rem; font-weight: 600; color: #f1f5f9; }}
        .match-chip .m-score {{ font-size: 1.02rem; font-weight: 800; margin-top: 2px; font-variant-numeric: tabular-nums; }}
        .match-chip.win .m-score {{ color: #66bb6a; }}
        .match-chip.draw .m-score {{ color: #ffd54f; }}
        .match-chip.loss .m-score {{ color: #ff6b6b; }}
        .match-chip .m-date {{ font-size: 0.74rem; color: var(--muted); margin-top: 2px; }}

        .info-note {{
            background: rgba(255, 193, 7, 0.12);
            border-left: 4px solid var(--draw);
            padding: 10px 14px;
            border-radius: 8px;
            color: #ffe082;
            margin-bottom: 12px;
            font-size: 0.88rem;
            display: flex;
            justify-content: space-between;
            flex-wrap: wrap;
            gap: 8px;
        }}
        .footer {{
            text-align: center;
            color: #94a3b8;
            margin-top: 26px;
            font-size: 0.85rem;
            padding-top: 16px;
            border-top: 1px solid rgba(255, 255, 255, 0.08);
        }}
        @media (max-width: 720px) {{
            .match-title {{ font-size: 1.4rem; }}
            .tahmin-ana {{ font-size: 1.3rem; }}
            .cards {{ grid-template-columns: repeat(3, 1fr); gap: 8px; }}
            .card {{ padding: 12px 8px; }}
            .card .number {{ font-size: 1.3rem; }}
            .venue-grid {{ grid-template-columns: 1fr 1fr; gap: 8px; }}
            .venue-col {{ padding: 10px; }}
            th, td {{ padding: 7px 4px; font-size: 0.78rem; }}
            .section {{ padding: 14px 12px; }}
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>⚽ <span>Futbol</span>Analiz</h1>
            <a href="/" class="back-btn">← Yeni Analiz</a>
        </div>

        <div class="match-title">
            <span class="ev-n">{ev}</span> <span class="vs">⚡</span> <span class="dep-n">{dep}</span>
        </div>
        <div class="lig-badge">🏆 {s['lig']} · {s['son_sezon']}</div>

        <div class="tahmin-box">
            <h3>🎯 MAÇ TAHMİNİ VE ORANLAR</h3>
            <div class="tahmin-ana">{th['sonuc']}</div>
            <div class="tahmin-guven">📊 Güven: %{th['guven']}</div>

            <div class="bar-labels">
                <span class="label-ev">🏠 {ev}</span>
                <span class="label-ber">⚖️ Beraberlik</span>
                <span class="label-dep">🚗 {dep}</span>
            </div>

            <div class="olasilik-bar">
                <div style="background:#4CAF50; color:#fff; width:{ev_w}%;">%{th['ev_o']}</div>
                <div style="background:#FFC107; color:#1e293b; width:{ber_w}%;">%{th['ber_o']}</div>
                <div style="background:#FF5722; color:#fff; width:{dep_w}%;">%{th['dep_o']}</div>
            </div>

            <div class="tahmin-ek">
                <span>📊 Beklenen Gol: {th['bek_gol']}</span>
                <span>⚽ {th['gol']}</span>
                <span>🥅 {th['btts']}</span>
            </div>
        </div>

        <div class="cards">
            <div class="card">
                <div class="number">🏠 {gp['ev']}</div>
                <div class="label">{ev} Güç Puanı</div>
            </div>
            <div class="card">
                <div class="number gold">{gp['ev_xg']} - {gp['dep_xg']}</div>
                <div class="label">Beklenen Gol (xG)</div>
            </div>
            <div class="card">
                <div class="number orange">🚗 {gp['dep']}</div>
                <div class="label">{dep} Güç Puanı</div>
            </div>
        </div>

        <div class="section">
            <h2>📊 İki Takım Karşılaştırması <span class="sec-note">Bu Sezon ({s['son_sezon']})</span></h2>
            <table>
                <thead>
                    <tr><th>İstatistik Kalemi</th><th>🏠 {ev}</th><th>🚗 {dep}</th><th>Üstün Taraf</th></tr>
                </thead>
                <tbody>
                    {sezon_table_rows}
                </tbody>
            </table>
        </div>

        <div class="section">
            <h2>🏟️ Bu Sezon Tüm Maç Skorları <span class="sec-note">İç Saha &amp; Deplasman</span></h2>
            <div class="venue-grid">
                <div class="venue-col">
                    <div class="venue-title ev"><span>🏠 {ev}</span><span class="sec-note">İç Saha ({hs['mac']})</span></div>
                    <div class="venue-mini">
                        <div><strong>{hs['galibiyet']}</strong><span style="color:#66bb6a">G (%{hs['galibiyet_yuzde']})</span></div>
                        <div><strong>{hs['beraberlik']}</strong><span style="color:#ffd54f">B (%{hs['beraberlik_yuzde']})</span></div>
                        <div><strong>{hs['maglubiyet']}</strong><span style="color:#ff6b6b">M (%{hs['maglubiyet_yuzde']})</span></div>
                    </div>
                    <div class="venue-avg">
                        <span>Gol: <b>{hs['atilan_gol']}-{hs['yenen_gol']}</b></span>
                        <span>Ort: <b>{hs['gol_pm']}-{hs['yenen_gol_pm']}</b></span>
                    </div>
                    <div class="matches-stack">
                        {ev_all_html if ev_all_html else '<div class="sec-note">Bu sezon iç saha maçı yok.</div>'}
                    </div>
                </div>

                <div class="venue-col">
                    <div class="venue-title dep"><span>✈️ {dep}</span><span class="sec-note">Deplasman ({as_['mac']})</span></div>
                    <div class="venue-mini">
                        <div><strong>{as_['galibiyet']}</strong><span style="color:#66bb6a">G (%{as_['galibiyet_yuzde']})</span></div>
                        <div><strong>{as_['beraberlik']}</strong><span style="color:#ffd54f">B (%{as_['beraberlik_yuzde']})</span></div>
                        <div><strong>{as_['maglubiyet']}</strong><span style="color:#ff6b6b">M (%{as_['maglubiyet_yuzde']})</span></div>
                    </div>
                    <div class="venue-avg">
                        <span>Gol: <b>{as_['atilan_gol']}-{as_['yenen_gol']}</b></span>
                        <span>Ort: <b>{as_['gol_pm']}-{as_['yenen_gol_pm']}</b></span>
                    </div>
                    <div class="matches-stack">
                        {dep_all_html if dep_all_html else '<div class="sec-note">Bu sezon deplasman maçı yok.</div>'}
                    </div>
                </div>
            </div>
        </div>

        <div class="section">
            <h2>📈 Genel İstatistikler <span class="sec-note">Tüm Sezonlar ({int(_safe_float(h1.get('Sezon_Sayisi', 0)))} Sezon)</span></h2>
            <div class="info-note">
                <span>📅 {ev}: {h1.get('Ilk_Sezon', '-')} – {h1.get('Son_Sezon', '-')}</span>
                <span>📅 {dep}: {h2.get('Ilk_Sezon', '-')} – {h2.get('Son_Sezon', '-')}</span>
            </div>
            <table>
                <thead>
                    <tr><th>İstatistik Kalemi</th><th>🏠 {ev}</th><th>🚗 {dep}</th><th>Üstün Taraf</th></tr>
                </thead>
                <tbody>
                    {genel_table_rows}
                </tbody>
            </table>
        </div>

        <div class="section">
            <h2>⚔️ İki Takım Arasındaki Geçmiş Maç Skorları (H2H)</h2>
            <div class="cards" style="margin-bottom:14px;">
                <div class="card">
                    <div class="number">{h2h_stats['ev_g']}</div>
                    <div class="label">{ev} Galibiyet</div>
                </div>
                <div class="card">
                    <div class="number gold">{h2h_stats['ber']}</div>
                    <div class="label">Beraberlik</div>
                </div>
                <div class="card">
                    <div class="number orange">{h2h_stats['dep_g']}</div>
                    <div class="label">{dep} Galibiyet</div>
                </div>
            </div>
            <table>
                <thead>
                    <tr><th>Tarih</th><th>Ev Sahibi</th><th>Skor</th><th>Deplasman</th><th>Sonuç</th></tr>
                </thead>
                <tbody>
                    {h2h_rows if h2h_rows else '<tr><td colspan="5">Kayıtlı maç bulunamadı.</td></tr>'}
                </tbody>
            </table>
        </div>

        <div class="footer">
            ⚠️ Bu tahminler geçmiş verilere dayanır, kesin sonuç değildir. · Veri Kaynağı: {s['veri_kaynagi']}
        </div>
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
            font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
            background: radial-gradient(circle at top, #1e293b 0%, #0b1120 60%, #060a14 100%);
            color: #f8fafc; min-height: 100vh; margin: 0; padding: 20px;
            display: flex; justify-content: center; align-items: center;
        }
        .container {
            background: rgba(30, 41, 59, 0.78); backdrop-filter: blur(12px);
            border: 1px solid rgba(148, 163, 184, 0.18);
            border-radius: 22px; padding: 36px 28px; max-width: 480px;
            width: 100%; box-shadow: 0 14px 36px rgba(0, 0, 0, 0.45);
        }
        h1 { text-align: center; font-size: 2rem; margin: 0 0 8px 0; }
        h1 span { color: #34d399; }
        .subtitle { text-align: center; color: #94a3b8; margin-bottom: 24px; font-size: 0.92rem; }
        .form-group { margin-bottom: 16px; }
        label { display: block; margin-bottom: 7px; font-weight: 600; color: #e2e8f0; font-size: 0.92rem; }
        select {
            width: 100%; padding: 12px 14px; border: 1px solid rgba(148, 163, 184, 0.2); border-radius: 12px;
            background: rgba(15, 23, 42, 0.85); color: #f8fafc; font-size: 0.98rem;
            cursor: pointer;
        }
        select:focus { outline: none; border-color: #34d399; box-shadow: 0 0 0 2px rgba(52, 211, 153, 0.25); }
        button {
            width: 100%; padding: 14px; border: none; border-radius: 12px;
            background: linear-gradient(135deg, #10b981, #059669);
            color: #fff; font-size: 1.08rem; font-weight: 700;
            cursor: pointer; margin-top: 10px;
        }
        button:hover { filter: brightness(1.06); }
        .error {
            background: rgba(248, 113, 113, 0.15); border: 1px solid rgba(248, 113, 113, 0.45);
            padding: 10px; border-radius: 12px; margin-top: 14px; color: #fca5a5;
            text-align: center; font-size: 0.88rem;
        }
        .footer { text-align: center; color: #64748b; font-size: 0.8rem; margin-top: 20px; }

        @media (max-width: 768px) {
            body { padding: 14px; align-items: flex-start; padding-top: 24px; }
            .container { padding: 24px 18px; border-radius: 18px; max-width: 100%; }
            h1 { font-size: 1.75rem; }
            select { font-size: 16px; padding: 13px 14px; }
            button { font-size: 1.08rem; padding: 15px; margin-top: 14px; }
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
