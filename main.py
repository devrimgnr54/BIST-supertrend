from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

TZ = ZoneInfo("Europe/Istanbul")
TICKERS = [
    "AKBNK.IS", "ASELS.IS", "ASTOR.IS", "BIMAS.IS", "EKGYO.IS",
    "ENKAI.IS", "EREGL.IS", "FROTO.IS", "GARAN.IS", "GUBRF.IS",
    "ISCTR.IS", "KCHOL.IS", "KRDMD.IS", "MGROS.IS", "PGSUS.IS",
    "SAHOL.IS", "SASA.IS", "SISE.IS", "TAVHL.IS", "TCELL.IS",
    "THYAO.IS", "TOASO.IS", "TUPRS.IS", "TTKOM.IS", "VAKBN.IS",
    "YKBNK.IS", "AEFES.IS", "PETKM.IS", "TRALT.IS", "TRMET.IS",
]

def clean_frame(df: pd.DataFrame, ticker: str) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        if ticker in df.columns.get_level_values(-1):
            df = df.xs(ticker, axis=1, level=-1)
        else:
            df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=lambda x: str(x).lower().replace(" ", "_"))
    needed = ["open", "high", "low", "close", "volume"]
    if not all(c in df.columns for c in needed):
        return pd.DataFrame()
    df = df[needed].dropna(subset=["open", "high", "low", "close"])
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    return df

def indicators(df: pd.DataFrame) -> pd.DataFrame:
    x = df.copy()
    h, l, c, v = x.high, x.low, x.close, x.volume
    prev_c = c.shift(1)
    tr = pd.concat([(h-l), (h-prev_c).abs(), (l-prev_c).abs()], axis=1).max(axis=1)
    x["atr"] = tr.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    up, down = h.diff(), -l.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=x.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=x.index)
    atr_s = tr.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    plus_di = 100 * plus_dm.ewm(alpha=1/14, adjust=False, min_periods=14).mean() / atr_s.replace(0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=1/14, adjust=False, min_periods=14).mean() / atr_s.replace(0, np.nan)
    dx = 100 * (plus_di-minus_di).abs() / (plus_di+minus_di).replace(0, np.nan)
    x["adx"] = dx.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    x["obv"] = (np.sign(c.diff()).fillna(0) * v.fillna(0)).cumsum()
    denom = (h-l).replace(0, np.nan)
    mfm = (((c-l) - (h-c)) / denom).fillna(0)
    x["cmf"] = (mfm*v).rolling(20, min_periods=20).sum() / v.rolling(20, min_periods=20).sum().replace(0, np.nan)
    x["donchian_high_prev"] = h.rolling(20, min_periods=20).max().shift(1)
    x["donchian_low_prev"] = l.rolling(20, min_periods=20).min().shift(1)
    return x

def make_4h(hourly: pd.DataFrame) -> pd.DataFrame:
    if hourly.empty:
        return hourly
    local = hourly.tz_convert(TZ).copy()
    local = local[(local.index.hour >= 10) & (local.index.hour < 18)]
    if local.empty:
        return pd.DataFrame()
    local["_date"] = local.index.date
    local["_slot"] = ((local.index.hour - 10) // 4).astype(int)
    rows = []
    for (_, _), g in local.groupby(["_date", "_slot"]):
        g = g.sort_index()
        # Only complete 4-hour sessions are accepted (10-14 or 14-18).
        expected = 4
        if len(g) < expected:
            continue
        rows.append({
            "time": g.index[-1],
            "open": float(g.open.iloc[0]),
            "high": float(g.high.max()),
            "low": float(g.low.min()),
            "close": float(g.close.iloc[-1]),
            "volume": float(g.volume.fillna(0).sum()),
        })
    if not rows:
        return pd.DataFrame()
    out = pd.DataFrame(rows).set_index("time").sort_index()
    return out

def analyze(ticker: str) -> dict:
    try:
        raw_h = yf.download(ticker, period="730d", interval="1h", auto_adjust=False, progress=False, threads=False)
        raw_d = yf.download(ticker, period="2y", interval="1d", auto_adjust=False, progress=False, threads=False)
        h = clean_frame(raw_h, ticker)
        d = clean_frame(raw_d, ticker)
        bars = make_4h(h)
        if len(d) < 205 or len(bars) < 45:
            raise ValueError(f"Yetersiz geçmiş veri (günlük={len(d)}, 4s={len(bars)})")
        daily = d.copy()
        daily["ema50"] = daily.close.ewm(span=50, adjust=False).mean()
        daily["ema200"] = daily.close.ewm(span=200, adjust=False).mean()
        daily_trend = bool(daily.ema50.iloc[-1] > daily.ema200.iloc[-1])
        x = indicators(bars).dropna()
        if len(x) < 2:
            raise ValueError("İndikatör geçmişi yetersiz")
        last, prev = x.iloc[-1], x.iloc[-2]
        bar_time = x.index[-1]
        now = datetime.now(TZ)
        age_hours = (now - bar_time.to_pydatetime()).total_seconds() / 3600
        if age_hours > 96:
            raise ValueError("Son 4 saatlik mum güncel değil")
        breakout = last.close > last.donchian_high_prev
        flow_ok = last.cmf > 0 and last.obv > x.obv.iloc[-6]
        trend_ok = daily_trend and last.adx >= 20
        exit_break = last.close < last.donchian_low_prev
        if trend_ok and breakout and flow_ok:
            signal = "AL"
            reason = "Günlük EMA50>EMA200; 4 saatlik Donchian üst kırılımı, ADX≥20, CMF pozitif ve OBV yükseliyor."
        elif exit_break:
            signal = "SAT"
            reason = "Son kapanmış 4 saatlik mum Donchian alt bandının altında."
        elif not daily_trend:
            signal = "ALMA"
            reason = "Günlük EMA50, EMA200 üzerinde değil; ana trend filtresi geçilmedi."
        else:
            signal = "BEKLE"
            reason = "Tüm AL koşulları aynı anda oluşmadı."
        close = float(last.close)
        atr = float(last.atr)
        entry_low = close - 0.15 * atr if signal == "AL" else None
        entry_high = close + 0.15 * atr if signal == "AL" else None
        stop = close - 2 * atr if signal == "AL" else None
        target = close + 3 * atr if signal == "AL" else None
        return {
            "symbol": ticker.replace(".IS", ""), "signal": signal, "reason": reason,
            "close": round(close, 2), "bar_time": bar_time.isoformat(),
            "daily_ema50": round(float(daily.ema50.iloc[-1]), 2),
            "daily_ema200": round(float(daily.ema200.iloc[-1]), 2),
            "adx14": round(float(last.adx), 2), "cmf20": round(float(last.cmf), 3),
            "atr14": round(atr, 3),
            "entry_low": round(entry_low, 2) if entry_low is not None else None,
            "entry_high": round(entry_high, 2) if entry_high is not None else None,
            "stop": round(stop, 2) if stop is not None else None,
            "target": round(target, 2) if target is not None else None,
            "source": "Yahoo Finance (gecikmeli olabilir)",
        }
    except Exception as exc:
        return {"symbol": ticker.replace(".IS", ""), "signal": "VERİ YOK", "reason": str(exc),
                "close": None, "bar_time": None, "source": "Yahoo Finance"}

def main():
    results = [analyze(t) for t in TICKERS]
    rank = {"AL": 0, "SAT": 1, "BEKLE": 2, "ALMA": 3, "VERİ YOK": 4}
    results.sort(key=lambda r: (rank.get(r["signal"], 9), -(r.get("adx14") or 0)))
    candidates = [r for r in results if r["signal"] == "AL"][:3]
    report = {
        "generated_at": datetime.now(TZ).isoformat(),
        "timezone": "Europe/Istanbul",
        "universe": "BIST 30 (sabit sembol listesi; dönemsel endeks değişimleri ayrıca doğrulanmalı)",
        "data_note": "Yahoo Finance verisi gecikmeli olabilir; son kapanmış 4 saatlik mum kullanılır. Veri yoksa sinyal üretilmez.",
        "summary": {"symbols": len(results), "buy_candidates": len(candidates),
                    "data_errors": sum(r["signal"] == "VERİ YOK" for r in results)},
        "candidates": candidates,
        "results": results,
    }
    out = Path("docs/data")
    out.mkdir(parents=True, exist_ok=True)
    (out / "latest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False))

if __name__ == "__main__":
    main()
