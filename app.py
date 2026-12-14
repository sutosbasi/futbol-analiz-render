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
        ].iloc[::-1]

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

    sezon_rows_html = "".join([
        _comparison_row("Maç (MP)", _safe_float(c1.get("MP", 0)), _safe_float(c2.get("MP", 0)), "int"),
        _comparison_row("Atılan Gol", _safe_float(c1.get("Gls", 0)), _safe_float(c2.get("Gls", 0)), "int"),
        _comparison_row("Asist", _safe_float(c1.get("Ast", 0)), _safe_float(c2.get("Ast", 0)), "int"),
        _comparison_row("Yenilen Gol", _safe_float(c1.get("Keeper_GA", 0)), _safe_float(c2.get("Keeper_GA", 0)), "int"),
        _comparison_row("Maç Başı Gol", _safe_float(c1.get("Gls_pm", 0)), _safe_float(c2.get("Gls_pm", 0)), "num"),
        _comparison_row("Toplam Şut", _safe_float(c1.get("Sh", 0)), _safe_float(c2.get("Sh", 0)), "int"),
        _comparison_row("İsabetli Şut", _safe_float(c1.get("SoT", 0)), _safe_float(c2.get("SoT", 0)), "int"),
        _comparison_row("Şut İsabet %", _safe_float(c1.get("SoT_pct", 0)), _safe_float(c2.get("SoT_pct", 0)), "pct1"),
        _comparison_row("Gol / Şut %", _safe_float(c1.get("G_per_Sh", 0)), _safe_float(c2.get("G_per_Sh", 0)), "pct1"),
        _comparison_row("Topa Sahip Olma", _safe_float(c1.get("Poss", 0)), _safe_float(c2.get("Poss", 0)), "pct1"),
        _comparison_row("Sarı Kart", _safe_float(c1.get("CrdY", 0)), _safe_float(c2.get("CrdY", 0)), "int"),
        _comparison_row("Kırmızı Kart", _safe_float(c1.get("CrdR", 0)), _safe_float(c2.get("CrdR", 0)), "int"),
    ])

    genel_rows_html = "".join([
        _comparison_row("Toplam Maç", _safe_float(h1.get("Toplam_MP", 0)), _safe_float(h2.get("Toplam_MP", 0)), "int"),
        _comparison_row("Toplam Gol", _safe_float(h1.get("Toplam_Gls", 0)), _safe_float(h2.get("Toplam_Gls", 0)), "int"),
        _comparison_row("Toplam Yenilen", _safe_float(h1.get("Toplam_GA", 0)), _safe_float(h2.get("Toplam_GA", 0)), "int"),
        _comparison_row("Toplam Şut", _safe_float(h1.get("Toplam_Sh", 0)), _safe_float(h2.get("Toplam_Sh", 0)), "int"),
        _comparison_row("Toplam İsabet", _safe_float(h1.get("Toplam_SoT", 0)), _safe_float(h2.get("Toplam_SoT", 0)), "int"),
        _comparison_row("Maç Başı Gol", _safe_float(h1.get("Gls_pm", 0)), _safe_float(h2.get("Gls_pm", 0)), "num"),
        _comparison_row("Şut İsabet %", _safe_float(h1.get("SoT_pct", 0)), _safe_float(h2.get("SoT_pct", 0)), "pct1"),
        _comparison_row("Ort. Topa Sahip Olma", _safe_float(h1.get("Ort_Poss", 0)), _safe_float(h2.get("Ort_Poss", 0)), "pct1"),
    ])

    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>⚽ {ev} vs {dep} - Analiz</title>
    <style>
        :root {{
            --bg-1: #0b1120;
            --bg-2: #111827;
            --card: rgba(30, 41, 59, 0.78);
            --card-strong: rgba(15, 23, 42, 0.72);
            --border: rgba(148, 163, 184, 0.16);
            --text: #f8fafc;
            --muted: #94a3b8;
            --ev: #34d399;
            --dep: #38bdf8;
            --draw: #fbbf24;
            --loss: #f87171;
        }}
        * {{ box-sizing: border-box; }}
        body {{
            font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
            background: radial-gradient(circle at top, #1e293b 0%, var(--bg-1) 55%, #060a14 100%);
            color: var(--text);
            min-height: 100vh;
            margin: 0;
            padding: 18px 14px 36px;
            line-height: 1.45;
            font-size: 15px;
        }}
        .wrap {{ max-width: 920px; margin: 0 auto; }}
        .top-bar {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 14px;
            gap: 10px;
            flex-wrap: wrap;
        }}
        .back {{
            display: inline-flex;
            align-items: center;
            gap: 6px;
            color: var(--ev);
            text-decoration: none;
            font-weight: 600;
            font-size: 0.95rem;
            padding: 8px 12px;
            border-radius: 10px;
            background: rgba(52, 211, 153, 0.08);
            border: 1px solid rgba(52, 211, 153, 0.22);
        }}
        .badge {{
            font-size: 0.82rem;
            color: var(--muted);
            background: var(--card-strong);
            border: 1px solid var(--border);
            padding: 7px 12px;
            border-radius: 999px;
        }}
        .header {{
            background: linear-gradient(135deg, rgba(52, 211, 153, 0.12), rgba(56, 189, 248, 0.10));
            border: 1px solid var(--border);
            border-radius: 18px;
            padding: 22px 18px;
            margin-bottom: 18px;
            text-align: center;
            box-shadow: 0 12px 30px rgba(0, 0, 0, 0.28);
        }}
        .header h1 {{
            margin: 0 0 8px 0;
            font-size: 1.55rem;
            font-weight: 700;
            letter-spacing: -0.01em;
        }}
        .team-ev {{ color: var(--ev); }}
        .team-dep {{ color: var(--dep); }}
        .vs {{
            color: var(--muted);
            font-size: 0.85em;
            margin: 0 10px;
            font-weight: 600;
        }}
        .header .lig {{ color: var(--muted); font-size: 0.88rem; }}
        .card {{
            background: var(--card);
            backdrop-filter: blur(10px);
            border: 1px solid var(--border);
            border-radius: 16px;
            padding: 18px;
            margin-bottom: 18px;
            box-shadow: 0 8px 24px rgba(0, 0, 0, 0.22);
        }}
        .card h2 {{
            margin: 0 0 14px 0;
            font-size: 1.05rem;
            font-weight: 700;
            color: var(--text);
            border-bottom: 1px solid var(--border);
            padding-bottom: 10px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            flex-wrap: wrap;
        }}
        .card-sub {{ font-size: 0.78rem; color: var(--muted); font-weight: 500; }}
        .legend-strip {{
            display: flex;
            justify-content: space-between;
            font-size: 0.82rem;
            font-weight: 600;
            margin-bottom: 12px;
            gap: 10px;
        }}
        .legend-ev {{ color: var(--ev); }}
        .legend-dep {{ color: var(--dep); text-align: right; }}
        .cmp-row {{
            padding: 9px 0;
            border-bottom: 1px solid rgba(148, 163, 184, 0.09);
        }}
        .cmp-row:last-child {{ border-bottom: none; padding-bottom: 2px; }}
        .cmp-top {{
            display: grid;
            grid-template-columns: 76px 1fr 76px;
            align-items: center;
            gap: 8px;
            margin-bottom: 6px;
            font-size: 0.9rem;
        }}
        .cmp-lbl {{
            text-align: center;
            color: var(--muted);
            font-size: 0.84rem;
            font-weight: 500;
        }}
        .cmp-val {{ font-weight: 600; font-variant-numeric: tabular-nums; }}
        .cmp-val.ev {{ color: var(--ev); text-align: left; }}
        .cmp-val.dep {{ color: var(--dep); text-align: right; }}
        .cmp-val.lead {{ font-weight: 800; text-decoration: underline; text-underline-offset: 3px; }}
        .cmp-bar {{
            display: flex;
            height: 7px;
            border-radius: 999px;
            overflow: hidden;
            background: rgba(15, 23, 42, 0.8);
            gap: 2px;
        }}
        .cmp-fill-ev {{ background: var(--ev); height: 100%; border-radius: 999px 0 0 999px; }}
        .cmp-fill-dep {{ background: var(--dep); height: 100%; border-radius: 0 999px 999px 0; }}
        .grid3 {{
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 10px;
            margin-top: 10px;
        }}
        .stat-box {{
            background: var(--card-strong);
            border: 1px solid rgba(148, 163, 184, 0.12);
            border-radius: 12px;
            padding: 12px 10px;
            text-align: center;
        }}
        .stat-box .val {{
            font-size: 1.25rem;
            font-weight: 700;
            color: var(--ev);
            font-variant-numeric: tabular-nums;
        }}
        .stat-box.dep-box .val {{ color: var(--dep); }}
        .stat-box .lbl {{ font-size: 0.78rem; color: var(--muted); margin-top: 4px; }}
        .tahmin-banner {{
            background: linear-gradient(135deg, rgba(16, 185, 129, 0.22), rgba(5, 150, 105, 0.16));
            border: 1px solid rgba(52, 211, 153, 0.35);
            color: #ecfdf5;
            padding: 15px;
            border-radius: 14px;
            text-align: center;
            margin: 14px 0;
        }}
        .tahmin-banner .sonuc {{ font-size: 1.2rem; font-weight: 700; }}
        .tahmin-banner .guven {{ font-size: 0.88rem; color: #a7f3d0; margin-top: 3px; }}
        .prob-block {{ margin: 10px 0 4px; }}
        .bar-row {{
            display: grid;
            grid-template-columns: 110px 1fr 56px;
            align-items: center;
            gap: 10px;
            margin: 8px 0;
            font-size: 0.88rem;
        }}
        .bar-row .lbl {{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: #e2e8f0; }}
        .bar-row .bar {{
            height: 9px;
            background: rgba(15, 23, 42, 0.85);
            border-radius: 999px;
            overflow: hidden;
        }}
        .bar-row .bar span {{ display: block; height: 100%; background: var(--ev); border-radius: 999px; }}
        .bar-row .pct {{ text-align: right; font-weight: 600; font-variant-numeric: tabular-nums; }}
        .venue-grid {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 14px;
            margin-top: 10px;
        }}
        .venue-col {{
            background: var(--card-strong);
            border: 1px solid rgba(148, 163, 184, 0.14);
            border-radius: 14px;
            padding: 14px;
        }}
        .venue-title {{
            font-weight: 700;
            font-size: 0.96rem;
            padding-bottom: 8px;
            margin-bottom: 10px;
            border-bottom: 1px solid rgba(148, 163, 184, 0.14);
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 6px;
        }}
        .venue-title.ev {{ color: var(--ev); }}
        .venue-title.dep {{ color: var(--dep); }}
        .venue-mini {{
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 6px;
            margin-bottom: 10px;
            text-align: center;
        }}
        .venue-mini div {{
            background: rgba(30, 41, 59, 0.65);
            border-radius: 8px;
            padding: 7px 4px;
            font-size: 0.78rem;
        }}
        .venue-mini strong {{ display: block; font-size: 0.98rem; color: var(--text); }}
        .venue-avg {{
            font-size: 0.8rem;
            color: var(--muted);
            margin-bottom: 10px;
            display: flex;
            justify-content: space-between;
        }}
        .matches-stack {{
            display: flex;
            flex-direction: column;
            gap: 6px;
            max-height: 360px;
            overflow-y: auto;
            padding-right: 2px;
        }}
        .match-chip {{
            display: flex;
            flex-direction: column;
            background: rgba(15, 23, 42, 0.82);
            border-left: 3px solid var(--muted);
            border-radius: 9px;
            padding: 8px 10px;
        }}
        .match-chip.win {{ border-left-color: var(--ev); }}
        .match-chip.draw {{ border-left-color: var(--draw); }}
        .match-chip.loss {{ border-left-color: var(--loss); }}
        .match-chip .m-opp {{ font-size: 0.86rem; font-weight: 600; color: #e2e8f0; }}
        .match-chip .m-score {{ font-size: 1.02rem; font-weight: 800; margin-top: 2px; font-variant-numeric: tabular-nums; }}
        .match-chip.win .m-score {{ color: var(--ev); }}
        .match-chip.draw .m-score {{ color: var(--draw); }}
        .match-chip.loss .m-score {{ color: var(--loss); }}
        .match-chip .m-date {{ font-size: 0.73rem; color: var(--muted); margin-top: 2px; }}
        .meta-line {{
            display: flex;
            justify-content: space-between;
            font-size: 0.82rem;
            color: var(--muted);
            margin-top: 10px;
            padding-top: 10px;
            border-top: 1px solid rgba(148, 163, 184, 0.12);
            flex-wrap: wrap;
            gap: 8px;
        }}
        table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
        th, td {{ padding: 8px 6px; text-align: center; }}
        th {{ color: var(--muted); font-weight: 600; font-size: 0.8rem; }}
        td {{ border-top: 1px solid rgba(148, 163, 184, 0.08); }}
        .kazan {{ color: var(--ev); font-weight: 600; }}
        .kayip {{ color: var(--loss); font-weight: 600; }}
        .ber {{ color: var(--draw); font-weight: 600; }}
        .footer {{ text-align: center; color: var(--muted); font-size: 0.78rem; margin-top: 22px; }}
        @media (max-width: 720px) {{
            body {{ font-size: 14px; padding: 12px 10px 28px; }}
            .header h1 {{ font-size: 1.25rem; }}
            .venue-grid {{ grid-template-columns: 1fr 1fr; gap: 8px; }}
            .venue-col {{ padding: 10px; }}
            .cmp-top {{ grid-template-columns: 64px 1fr 64px; font-size: 0.84rem; }}
            .grid3 {{ grid-template-columns: repeat(3, 1fr); gap: 7px; }}
            .stat-box {{ padding: 10px 6px; }}
            .stat-box .val {{ font-size: 1.08rem; }}
            th, td {{ padding: 6px 3px; font-size: 0.78rem; }}
        }}
    </style>
</head>
<body>
<div class="wrap">
    <div class="top-bar">
        <a class="back" href="/">← Yeni Analiz</a>
        <span class="badge">{s['lig']} · {s['son_sezon']}</span>
    </div>

    <div class="header">
        <h1>
            <span class="team-ev">{ev}</span>
            <span class="vs">vs</span>
            <span class="team-dep">{dep}</span>
        </h1>
        <div class="lig">Sezon bazlı form, karşılaştırma barları ve ikili rekabet özeti</div>
    </div>

    <div class="card">
        <h2>⚡ Güç Puanları &amp; Tahmin Özeti <span class="card-sub">{s['son_sezon']}</span></h2>
        <div class="grid3">
            <div class="stat-box"><div class="val">{gp['ev']}</div><div class="lbl">{ev} Gücü</div></div>
            <div class="stat-box"><div class="val">{th['bek_gol']}</div><div class="lbl">Toplam xG</div></div>
            <div class="stat-box dep-box"><div class="val">{gp['dep']}</div><div class="lbl">{dep} Gücü</div></div>
        </div>
        <div class="tahmin-banner">
            <div class="sonuc">{th['sonuc']}</div>
            <div class="guven">Model Güveni: %{th['guven']}</div>
        </div>
        <div class="prob-block">
            <div class="bar-row"><div class="lbl">{ev}</div><div class="bar"><span style="width:{th['ev_o']}%;background:var(--ev)"></span></div><div class="pct" style="color:var(--ev)">%{th['ev_o']}</div></div>
            <div class="bar-row"><div class="lbl">Beraberlik</div><div class="bar"><span style="width:{th['ber_o']}%;background:var(--draw)"></span></div><div class="pct" style="color:var(--draw)">%{th['ber_o']}</div></div>
            <div class="bar-row"><div class="lbl">{dep}</div><div class="bar"><span style="width:{th['dep_o']}%;background:var(--dep)"></span></div><div class="pct" style="color:var(--dep)">%{th['dep_o']}</div></div>
        </div>
        <div class="grid3" style="margin-top:12px;">
            <div class="stat-box"><div class="val">{gp['ev_xg']} - {gp['dep_xg']}</div><div class="lbl">Beklenen Gol (xG)</div></div>
            <div class="stat-box"><div class="val" style="font-size:0.95rem;">{th['gol']}</div><div class="lbl">2.5 Gol Beklentisi</div></div>
            <div class="stat-box"><div class="val" style="font-size:0.95rem;">{th['btts']}</div><div class="lbl">Karşılıklı Gol</div></div>
        </div>
    </div>

    <div class="card">
        <h2>📊 Bu Sezon Karşılaştırma <span class="card-sub">{s['son_sezon']}</span></h2>
        <div class="legend-strip">
            <span class="legend-ev">● {ev}</span>
            <span class="legend-dep">{dep} ●</span>
        </div>
        {sezon_rows_html}
    </div>

    <div class="card">
        <h2>🏟️ Bu Sezon Tüm Maç Skorları <span class="card-sub">İç Saha &amp; Deplasman</span></h2>
        <div class="venue-grid">
            <div class="venue-col">
                <div class="venue-title ev"><span>🏠 {ev}</span><span class="card-sub">İç Saha ({hs['mac']})</span></div>
                <div class="venue-mini">
                    <div><strong>{hs['galibiyet']}</strong><span style="color:var(--ev)">G (%{hs['galibiyet_yuzde']})</span></div>
                    <div><strong>{hs['beraberlik']}</strong><span style="color:var(--draw)">B (%{hs['beraberlik_yuzde']})</span></div>
                    <div><strong>{hs['maglubiyet']}</strong><span style="color:var(--loss)">M (%{hs['maglubiyet_yuzde']})</span></div>
                </div>
                <div class="venue-avg">
                    <span>Gol: <b>{hs['atilan_gol']}-{hs['yenen_gol']}</b></span>
                    <span>Ort: <b>{hs['gol_pm']}-{hs['yenen_gol_pm']}</b></span>
                </div>
                <div class="matches-stack">
                    {ev_all_html if ev_all_html else '<div class="badge">Bu sezon iç saha maçı yok.</div>'}
                </div>
            </div>

            <div class="venue-col">
                <div class="venue-title dep"><span>✈️ {dep}</span><span class="card-sub">Deplasman ({as_['mac']})</span></div>
                <div class="venue-mini">
                    <div><strong>{as_['galibiyet']}</strong><span style="color:var(--ev)">G (%{as_['galibiyet_yuzde']})</span></div>
                    <div><strong>{as_['beraberlik']}</strong><span style="color:var(--draw)">B (%{as_['beraberlik_yuzde']})</span></div>
                    <div><strong>{as_['maglubiyet']}</strong><span style="color:var(--loss)">M (%{as_['maglubiyet_yuzde']})</span></div>
                </div>
                <div class="venue-avg">
                    <span>Gol: <b>{as_['atilan_gol']}-{as_['yenen_gol']}</b></span>
                    <span>Ort: <b>{as_['gol_pm']}-{as_['yenen_gol_pm']}</b></span>
                </div>
                <div class="matches-stack">
                    {dep_all_html if dep_all_html else '<div class="badge">Bu sezon deplasman maçı yok.</div>'}
                </div>
            </div>
        </div>
    </div>

    <div class="card">
        <h2>📚 Tüm Sezonlar Karşılaştırma <span class="card-sub">Genel Performans</span></h2>
        <div class="legend-strip">
            <span class="legend-ev">● {ev} ({_safe_int(h1.get('Sezon_Sayisi', 0))} sezon)</span>
            <span class="legend-dep">{dep} ({_safe_int(h2.get('Sezon_Sayisi', 0))} sezon) ●</span>
        </div>
        {genel_rows_html}
        <div class="meta-line">
            <span>{ev}: {h1.get('Ilk_Sezon', '-')} → {h1.get('Son_Sezon', '-')}</span>
            <span>{dep}: {h2.get('Ilk_Sezon', '-')} → {h2.get('Son_Sezon', '-')}</span>
        </div>
    </div>

    <div class="card">
        <h2>🤝 İkili Rekabet (H2H)</h2>
        <div class="grid3">
            <div class="stat-box"><div class="val">{h2h_stats['ev_g']}</div><div class="lbl">{ev} Galibiyet</div></div>
            <div class="stat-box"><div class="val" style="color:var(--draw)">{h2h_stats['ber']}</div><div class="lbl">Beraberlik</div></div>
            <div class="stat-box dep-box"><div class="val">{h2h_stats['dep_g']}</div><div class="lbl">{dep} Galibiyet</div></div>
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
