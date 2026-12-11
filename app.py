import os
import time
import math
from typing import Dict, Any, List
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="Futbol Analiz ve Tahmin Sistemi", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Google E-Tablolar CSV Yayin Linkleri (Render Environment Variables uzerinden tanimlanir)
SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "1SHUYMxNDbY7VtMpOc-gNnDwGVfxZWSKU5hhb2M0Cfpg")
MACLAR_CSV_URL = os.getenv(
    "MACLAR_CSV_URL",
    f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/gviz/tq?tqx=out:csv&sheet=Maclar"
)
TAKIM_IST_CSV_URL = os.getenv(
    "TAKIM_IST_CSV_URL",
    f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/gviz/tq?tqx=out:csv&sheet=Takim_Istatistikleri"
)
COKLU_SEZON_CSV_URL = os.getenv(
    "COKLU_SEZON_CSV_URL",
    f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/gviz/tq?tqx=out:csv&sheet=Coklu_Sezon_Ozet"
)

CACHE_TTL = int(os.getenv("CACHE_TTL_SECONDS", "600"))  # 10 dakika RAM onbellek
_cache: Dict[str, Any] = {"timestamp": 0, "data": None}


def _clean_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(
        series.astype(str).str.replace("%", "", regex=False).str.replace(",", ".", regex=False).str.strip(),
        errors="coerce",
    ).fillna(0.0)


def load_sheets_data(force_refresh: bool = False) -> Dict[str, pd.DataFrame]:
    now = time.time()
    if not force_refresh and _cache["data"] is not None and (now - _cache["timestamp"] < CACHE_TTL):
        return _cache["data"]

    try:
        df_maclar = pd.read_csv(MACLAR_CSV_URL)
        df_takim = pd.read_csv(TAKIM_IST_CSV_URL)
        df_coklu = pd.read_csv(COKLU_SEZON_CSV_URL)
    except Exception as e:
        if _cache["data"] is not None:
            return _cache["data"]
        raise HTTPException(status_code=502, detail=f"Google E-Tablolar verisi okunamadi: {str(e)}")

    # Sutun temizligi
    df_maclar.columns = [c.strip() for c in df_maclar.columns]
    df_takim.columns = [c.strip() for c in df_takim.columns]
    df_coklu.columns = [c.strip() for c in df_coklu.columns]

    for col in ["Ev_Gol", "Dep_Gol", "Toplam_Gol"]:
        if col in df_maclar.columns:
            df_maclar[col] = _clean_numeric(df_maclar[col])

    for col in ["MP", "Gls", "Gls_pm", "Sh", "Sh_pm", "SoT", "SoT_pm", "SoT_pct", "G_per_SoT", "Poss", "GA", "GA_pm"]:
        if col in df_takim.columns:
            df_takim[col] = _clean_numeric(df_takim[col])

    # Takim_Istatistikleri icindeki en guncel sezon satirini sec (alttaki satir en guncel sezondur)
    df_takim_latest = df_takim.drop_duplicates(subset=["Lig", "Takim"], keep="last").copy()
    mask_mp = df_takim_latest["MP"] > 0
    df_takim_latest.loc[mask_mp, "Gls_pm"] = df_takim_latest.loc[mask_mp, "Gls"] / df_takim_latest.loc[mask_mp, "MP"]
    df_takim_latest.loc[mask_mp, "GA_pm"] = df_takim_latest.loc[mask_mp, "GA"] / df_takim_latest.loc[mask_mp, "MP"]
    df_takim_latest.loc[mask_mp, "Sh_pm"] = df_takim_latest.loc[mask_mp, "Sh"] / df_takim_latest.loc[mask_mp, "MP"]
    df_takim_latest.loc[mask_mp, "SoT_pm"] = df_takim_latest.loc[mask_mp, "SoT"] / df_takim_latest.loc[mask_mp, "MP"]
    mask_sh = df_takim_latest["Sh"] > 0
    df_takim_latest.loc[mask_sh, "SoT_pct"] = (df_takim_latest.loc[mask_sh, "SoT"] / df_takim_latest.loc[mask_sh, "Sh"]) * 100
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


@app.get("/api/analyze")
def analyze_match(
    lig: str = Query(...),
    ev: str = Query(...),
    dep: str = Query(...),
    refresh: bool = False,
):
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

    # Gecmis tum sezonlar ozeti
    ev_hist_df = df_coklu[(df_coklu["Lig"] == lig) & (df_coklu["Takim"] == ev)]
    dep_hist_df = df_coklu[(df_coklu["Lig"] == lig) & (df_coklu["Takim"] == dep)]
    ev_hist = ev_hist_df.iloc[0].to_dict() if not ev_hist_df.empty else {}
    dep_hist = dep_hist_df.iloc[0].to_dict() if not dep_hist_df.empty else {}

    son_sezon = ev_hist.get("Son_Sezon", "2026-2027")

    # Bu sezon ic / dis saha performansi
    m_lig = df_maclar[df_maclar["Lig"] == lig]
    m_cur = m_lig[m_lig["Sezon"] == son_sezon]

    ev_home_cur = m_cur[m_cur["Ev_Sahibi"] == ev]
    dep_away_cur = m_cur[m_cur["Deplasman"] == dep]

    ev_home_win_rate = (ev_home_cur["Sonuc"] == "MS 1").mean() if len(ev_home_cur) > 0 else 0.5
    dep_away_win_rate = (dep_away_cur["Sonuc"] == "MS 2").mean() if len(dep_away_cur) > 0 else 0.35

    # Bu sezona gore Guc Puani (1500 baz puan uzerinden)
    ev_power = round(
        1500
        + (ev_cur["Gls_pm"] - ev_cur["GA_pm"]) * 140
        + (ev_cur["SoT_pct"] - 33.0) * 6
        + (ev_cur["Poss"] - 50.0) * 4
        + ev_home_win_rate * 120,
        1,
    )
    dep_power = round(
        1500
        + (dep_cur["Gls_pm"] - dep_cur["GA_pm"]) * 140
        + (dep_cur["SoT_pct"] - 33.0) * 6
        + (dep_cur["Poss"] - 50.0) * 4
        + dep_away_win_rate * 120,
        1,
    )

    # Beklenen Gol (xG) ve Olasiliklar
    ev_xg = round(max(0.25, (ev_cur["Gls_pm"] * 0.6 + dep_cur["GA_pm"] * 0.4) * 1.08), 2)
    dep_xg = round(max(0.20, (dep_cur["Gls_pm"] * 0.6 + ev_cur["GA_pm"] * 0.4) * 0.94), 2)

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

    # H2H Gecmis Maclar
    h2h_df = m_lig[
        ((m_lig["Ev_Sahibi"] == ev) & (m_lig["Deplasman"] == dep))
        | ((m_lig["Ev_Sahibi"] == dep) & (m_lig["Deplasman"] == ev))
    ].sort_values(by="Tarih", ascending=False)

    h2h_list: List[Dict[str, Any]] = []
    for _, r in h2h_df.iterrows():
        h2h_list.append({
            "Tarih": str(r.get("Tarih", "")),
            "Sezon": str(r.get("Sezon", "")),
            "Ev_Sahibi": str(r.get("Ev_Sahibi", "")),
            "Deplasman": str(r.get("Deplasman", "")),
            "Skor": f"{int(r.get('Ev_Gol', 0))} - {int(r.get('Dep_Gol', 0))}",
            "Sonuc": str(r.get("Sonuc", "")),
            "KG": str(r.get("KG_Var_Yok", "")),
        })

    return {
        "son_sezon": son_sezon,
        "guc_puanlari": {
            "ev": ev_power,
            "dep": dep_power,
            "ev_xg": ev_xg,
            "dep_xg": dep_xg,
            "toplam_xg": round(ev_xg + dep_xg, 2),
            "ms1": round(p_ms1 * 100, 1),
            "ms0": round(p_ms0 * 100, 1),
            "ms2": round(p_ms2 * 100, 1),
            "ust25": round(p_over25 * 100, 1),
            "kg_var": round(p_btts * 100, 1),
        },
        "bu_sezon": {"ev": ev_cur, "dep": dep_cur},
        "gecmis_sezonlar": {"ev": ev_hist, "dep": dep_hist},
        "h2h": h2h_list,
    }


@app.get("/", response_class=HTMLResponse)
def index():
    return HTML_PAGE


HTML_PAGE = """<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Futbol Analiz ve Tahmin Sistemi</title>
  <style>
    :root { --bg: #0f172a; --card: #1e293b; --accent: #10b981; --text: #f8fafc; --muted: #94a3b8; --border: #334155; }
    * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    body { margin: 0; background: var(--bg); color: var(--text); padding: 14px; }
    .container { max-width: 780px; margin: 0 auto; }
    h1 { font-size: 1.25rem; margin: 0 0 12px; color: var(--accent); display: flex; justify-content: space-between; align-items: center; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; margin-bottom: 14px; }
    .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .grid-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; text-align: center; }
    label { display: block; font-size: 0.78rem; color: var(--muted); margin-bottom: 4px; }
    select, button { width: 100%; padding: 10px; border-radius: 8px; border: 1px solid var(--border); background: #0f172a; color: var(--text); font-size: 0.95rem; }
    button { background: var(--accent); color: #052e16; font-weight: 700; border: none; cursor: pointer; margin-top: 10px; }
    button.sec { background: #334155; color: var(--text); width: auto; padding: 6px 10px; font-size: 0.78rem; margin: 0; }
    .stat-box { background: #0f172a; border-radius: 8px; padding: 10px; }
    .stat-val { font-size: 1.25rem; font-weight: 700; color: var(--accent); }
    .stat-lbl { font-size: 0.75rem; color: var(--muted); }
    table { width: 100%; border-collapse: collapse; font-size: 0.84rem; }
    th, td { padding: 8px 6px; border-bottom: 1px solid var(--border); text-align: center; }
    th:first-child, td:first-child { text-align: left; color: var(--muted); }
    h2 { font-size: 0.98rem; margin: 0 0 10px; color: #e2e8f0; }
    .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.75rem; background: #064e3b; color: #6ee7b7; }
  </style>
</head>
<body>
<div class="container">
  <h1>⚽ Futbol Analiz Sistemi <button class="sec" onclick="init(true)">↻ Veriyi Yenile</button></h1>
  <div class="card">
    <label>Lig Seçimi</label>
    <select id="ligSel" onchange="onLigChange()"></select>
    <div class="grid-2" style="margin-top:10px;">
      <div>
        <label>Ev Sahibi (Aktif Sezon)</label>
        <select id="evSel"></select>
      </div>
      <div>
        <label>Deplasman (Aktif Sezon)</label>
        <select id="depSel"></select>
      </div>
    </div>
    <button onclick="analyze()">Analiz Et</button>
  </div>

  <div id="result" style="display:none;">
    <div class="card">
      <h2>⚡ Güç Puanları & Tahmin (<span id="sezonTag"></span>)</h2>
      <div class="grid-2" style="margin-bottom:10px;">
        <div class="stat-box"><div class="stat-lbl">Ev Sahibi Güç Puanı</div><div class="stat-val" id="evPow">-</div></div>
        <div class="stat-box"><div class="stat-lbl">Deplasman Güç Puanı</div><div class="stat-val" id="depPow">-</div></div>
      </div>
      <div class="grid-3">
        <div class="stat-box"><div class="stat-lbl">MS 1</div><div class="stat-val" id="ms1">-</div></div>
        <div class="stat-box"><div class="stat-lbl">MS 0</div><div class="stat-val" id="ms0">-</div></div>
        <div class="stat-box"><div class="stat-lbl">MS 2</div><div class="stat-val" id="ms2">-</div></div>
      </div>
      <div class="grid-3" style="margin-top:8px;">
        <div class="stat-box"><div class="stat-lbl">Beklenen Gol (xG)</div><div class="stat-val" id="xgTot">-</div></div>
        <div class="stat-box"><div class="stat-lbl">2.5 ÜST</div><div class="stat-val" id="ust25">-</div></div>
        <div class="stat-box"><div class="stat-lbl">KG VAR</div><div class="stat-val" id="kgVar">-</div></div>
      </div>
    </div>

    <div class="card">
      <h2>🔥 Bu Sezon Performans Karşılaştırması</h2>
      <table>
        <thead><tr><th>Metrik</th><th id="thEv1">Ev</th><th id="thDep1">Dep</th></tr></thead>
        <tbody id="curBody"></tbody>
      </table>
    </div>

    <div class="card">
      <h2>📚 Geçmiş Tüm Sezonlar Karşılaştırması (2020–2027)</h2>
      <table>
        <thead><tr><th>Metrik</th><th id="thEv2">Ev</th><th id="thDep2">Dep</th></tr></thead>
        <tbody id="histBody"></tbody>
      </table>
    </div>

    <div class="card">
      <h2>⚔️ H2H Geçmiş Maçlar</h2>
      <table>
        <thead><tr><th>Tarih</th><th>Sezon</th><th>Maç</th><th>Skor</th></tr></thead>
        <tbody id="h2hBody"></tbody>
      </table>
    </div>
  </div>
</div>

<script>
let metaData = {};
async function init(refresh=false) {
  const res = await fetch('/api/meta?refresh=' + refresh);
  metaData = await res.json();
  const ligSel = document.getElementById('ligSel');
  ligSel.innerHTML = metaData.ligler.map(l => `<option value="${l}">${l}</option>`).join('');
  if (metaData.ligler.includes('Süper Lig')) ligSel.value = 'Süper Lig';
  onLigChange();
}
function onLigChange() {
  const lig = document.getElementById('ligSel').value;
  const takimlar = metaData.detay[lig]?.takimlar || [];
  const opts = takimlar.map(t => `<option value="${t}">${t}</option>`).join('');
  document.getElementById('evSel').innerHTML = opts;
  document.getElementById('depSel').innerHTML = opts;
  if (takimlar.length > 1) document.getElementById('depSel').selectedIndex = 1;
}
async function analyze() {
  const lig = document.getElementById('ligSel').value;
  const ev = document.getElementById('evSel').value;
  const dep = document.getElementById('depSel').value;
  const res = await fetch(`/api/analyze?lig=${encodeURIComponent(lig)}&ev=${encodeURIComponent(ev)}&dep=${encodeURIComponent(dep)}`);
  const d = await res.json();
  document.getElementById('result').style.display = 'block';
  document.getElementById('sezonTag').innerText = d.son_sezon;
  document.getElementById('evPow').innerText = d.guc_puanlari.ev;
  document.getElementById('depPow').innerText = d.guc_puanlari.dep;
  document.getElementById('ms1').innerText = '%' + d.guc_puanlari.ms1;
  document.getElementById('ms0').innerText = '%' + d.guc_puanlari.ms0;
  document.getElementById('ms2').innerText = '%' + d.guc_puanlari.ms2;
  document.getElementById('xgTot').innerText = `${d.guc_puanlari.ev_xg} - ${d.guc_puanlari.dep_xg}`;
  document.getElementById('ust25').innerText = '%' + d.guc_puanlari.ust25;
  document.getElementById('kgVar').innerText = '%' + d.guc_puanlari.kg_var;

  document.getElementById('thEv1').innerText = ev;
  document.getElementById('thDep1').innerText = dep;
  document.getElementById('thEv2').innerText = ev;
  document.getElementById('thDep2').innerText = dep;

  const c1 = d.bu_sezon.ev, c2 = d.bu_sezon.dep;
  const curRows = [
    ['Oynanan Maç (MP)', c1.MP, c2.MP],
    ['Atılan Gol (Gls)', c1.Gls, c2.Gls],
    ['Maç Başı Gol', c1.Gls_pm.toFixed(2), c2.Gls_pm.toFixed(2)],
    ['Yenilen Gol (GA)', c1.GA, c2.GA],
    ['Maç Başı Yenilen', c1.GA_pm.toFixed(2), c2.GA_pm.toFixed(2)],
    ['Toplam Şut (Sh)', c1.Sh, c2.Sh],
    ['İsabetli Şut (SoT)', c1.SoT, c2.SoT],
    ['Şut İsabet %', '%' + c1.SoT_pct.toFixed(1), '%' + c2.SoT_pct.toFixed(1)],
    ['Topa Sahip Olma %', '%' + c1.Poss.toFixed(1), '%' + c2.Poss.toFixed(1)],
  ];
  document.getElementById('curBody').innerHTML = curRows.map(r => `<tr><td>${r[0]}</td><td><b>${r[1]}</b></td><td><b>${r[2]}</b></td></tr>`).join('');

  const h1 = d.gecmis_sezonlar.ev, h2 = d.gecmis_sezonlar.dep;
  const histRows = [
    ['Sezon Sayısı', h1.Sezon_Sayisi || '-', h2.Sezon_Sayisi || '-'],
    ['Toplam Maç', h1.Toplam_MP || '-', h2.Toplam_MP || '-'],
    ['Toplam Gol', h1.Toplam_Gls || '-', h2.Toplam_Gls || '-'],
    ['Maç Başı Gol Ort.', (h1.Gls_pm || 0).toFixed(2), (h2.Gls_pm || 0).toFixed(2)],
    ['Toplam Şut', h1.Toplam_Sh || '-', h2.Toplam_Sh || '-'],
    ['İsabetli Şut', h1.Toplam_SoT || '-', h2.Toplam_SoT || '-'],
    ['Şut İsabet %', '%' + (h1.SoT_pct || 0).toFixed(1), '%' + (h2.SoT_pct || 0).toFixed(1)],
    ['Ort. Topa Sahip Olma', '%' + (h1.Ort_Poss || 0).toFixed(1), '%' + (h2.Ort_Poss || 0).toFixed(1)],
    ['Toplam Yenilen Gol', h1.Toplam_GA || '-', h2.Toplam_GA || '-'],
  ];
  document.getElementById('histBody').innerHTML = histRows.map(r => `<tr><td>${r[0]}</td><td>${r[1]}</td><td>${r[2]}</td></tr>`).join('');

  document.getElementById('h2hBody').innerHTML = d.h2h.map(m =>
    `<tr><td>${m.Tarih}</td><td>${m.Sezon}</td><td>${m.Ev_Sahibi} - ${m.Deplasman}</td><td><b>${m.Skor}</b></td></tr>`
  ).join('');
}
init();
</script>
</body>
</html>
"""
