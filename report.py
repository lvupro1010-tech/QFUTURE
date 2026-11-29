#!/usr/bin/env python3
"""
QFUTURE - Báo cáo sáng gửi Telegram (7h sáng giờ Việt Nam).

Nội dung: xu hướng D1/H4/H1, RSI/ADX, đỉnh/đáy hôm qua và 7 ngày, biên độ ATR,
nhận định chung, Fear & Greed (crypto) và tình trạng bot tín hiệu (đọc state.json).
Đây là nhận định theo quy tắc chỉ báo, không phải dự đoán.
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

VN = timezone(timedelta(hours=7))
BASE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE, "state.json")

SYMBOLS = {
    "BTC": {"binance": "BTCUSDT", "okx": "BTC-USDT", "label": "BTC/USDT", "crypto": True},
    "ETH": {"binance": "ETHUSDT", "okx": "ETH-USDT", "label": "ETH/USDT", "crypto": True},
    "PAXG": {"binance": "PAXGUSDT", "okx": "PAXG-USDT", "label": "PAXG/USDT (vàng)", "crypto": False},
}
TF_MS = {"15m": 15 * 60_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
LIMITS = {"15m": 150, "1h": 300, "4h": 400, "1d": 400}
OKX_BAR = {"15m": "15m", "1h": "1H", "4h": "4H", "1d": "1D"}


# ---------------------------------------------------------------- dữ liệu
def fetch_binance(symbol, interval, limit):
    r = requests.get("https://data-api.binance.vision/api/v3/klines",
                     params={"symbol": symbol, "interval": interval, "limit": limit}, timeout=20)
    r.raise_for_status()
    rows = r.json()
    if not rows:
        raise RuntimeError("Binance trả về rỗng")
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["t", "open", "high", "low", "close", "volume"]
    return df


def fetch_okx(inst, interval, limit):
    out, after = [], None
    while len(out) < limit:
        params = {"instId": inst, "bar": OKX_BAR[interval], "limit": "300"}
        if after:
            params["after"] = after
        r = requests.get("https://www.okx.com/api/v5/market/candles", params=params, timeout=20)
        r.raise_for_status()
        data = r.json().get("data", [])
        if not data:
            break
        out += data
        after = data[-1][0]
    if not out:
        raise RuntimeError("OKX trả về rỗng")
    df = pd.DataFrame(out).iloc[:, :6]
    df.columns = ["t", "open", "high", "low", "close", "volume"]
    return df


def fetch(cfg, interval, now_ms):
    try:
        df = fetch_binance(cfg["binance"], interval, LIMITS[interval])
    except Exception as e:  # noqa: BLE001
        print(f"  Binance lỗi ({e}); thử OKX...")
        df = fetch_okx(cfg["okx"], interval, LIMITS[interval])
    for col in df.columns:
        df[col] = pd.to_numeric(df[col])
    df["t"] = df["t"].astype("int64")
    df = df.drop_duplicates("t").sort_values("t").reset_index(drop=True)
    return df[df["t"] + TF_MS[interval] <= now_ms].reset_index(drop=True)  # chỉ nến đã đóng


# ---------------------------------------------------------------- chỉ báo
def rma(x, n):
    x = np.asarray(x, float)
    out = np.full(len(x), np.nan)
    valid = np.where(~np.isnan(x))[0]
    if len(valid) == 0 or len(x) - valid[0] < n:
        return out
    s = valid[0]
    out[s + n - 1] = x[s:s + n].mean()
    for i in range(s + n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def true_range(df):
    pc = df["close"].shift(1)
    return pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)


def last_rsi(df, n=14):
    chg = df["close"].diff()
    ru, rd = rma(chg.clip(lower=0).values, n), rma((-chg).clip(lower=0).values, n)
    if np.isnan(ru[-1]) or np.isnan(rd[-1]):
        return np.nan
    return 100.0 if rd[-1] == 0 else 100 - 100 / (1 + ru[-1] / rd[-1])


def last_adx(df, n=14):
    upm, dnm = df["high"].diff().values, -df["low"].diff().values
    plus = np.where((upm > dnm) & (upm > 0), upm, 0.0)
    minus = np.where((dnm > upm) & (dnm > 0), dnm, 0.0)
    plus[0] = minus[0] = np.nan
    trur = rma(true_range(df).values, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        dip, dim = 100 * rma(plus, n) / trur, 100 * rma(minus, n) / trur
        s = dip + dim
        adx = 100 * rma(np.abs(dip - dim) / np.where(s == 0, 1, s), n)
    return adx[-1]


def last_atr(df, n=14):
    return rma(true_range(df).values, n)[-1]


def trend(df):
    """1 = tăng, -1 = giảm, 0 = chưa rõ. Cùng quy tắc lọc khung lớn của bot tín hiệu."""
    e1, e2, c = ema(df["close"], 50).iloc[-1], ema(df["close"], 200).iloc[-1], df["close"].iloc[-1]
    if e1 > e2 and c > e2:
        return 1, c < e1  # (hướng, đang hồi về dưới EMA50)
    if e1 < e2 and c < e2:
        return -1, c > e1
    return 0, False


# ---------------------------------------------------------------- nội dung
def fmt(x):
    return f"{x:,.2f}"


def arrow(t):
    d, pullback = t
    if d == 1:
        return "↑ (hồi)" if pullback else "↑"
    if d == -1:
        return "↓ (hồi)" if pullback else "↓"
    return "→"


def adx_label(a):
    return "yếu" if a < 20 else ("vừa" if a < 30 else "mạnh")


def analyze(sym, cfg, now_ms):
    data = {tf: fetch(cfg, tf, now_ms) for tf in ("15m", "1h", "4h", "1d")}
    d15, d1h, d4h, d1d = data["15m"], data["1h"], data["4h"], data["1d"]
    if len(d1d) < 210 or len(d4h) < 210 or len(d1h) < 210 or len(d15) < 10:
        raise RuntimeError("không đủ nến để tính")

    price = float(d15["close"].iloc[-1])
    chg = (price / float(d15["close"].iloc[-97]) - 1) * 100 if len(d15) >= 97 else None
    t_d, t_4, t_1 = trend(d1d), trend(d4h), trend(d1h)
    score = 2 * t_d[0] + 2 * t_4[0] + t_1[0]
    rsi4, adx4 = last_rsi(d4h), last_adx(d4h)
    atr_d = last_atr(d1d)
    y = d1d.iloc[-1]
    w = d1d.iloc[-7:]
    y_range = float(y["high"] - y["low"])

    if score >= 3:
        icon, bias = "🟢", "Nghiêng TĂNG — ưu tiên theo hướng BUY, hạn chế SELL ngược xu hướng"
    elif score <= -3:
        icon, bias = "🔴", "Nghiêng GIẢM — ưu tiên theo hướng SELL, hạn chế BUY ngược xu hướng"
    else:
        icon, bias = "⚪", "Xu hướng chưa rõ — thận trọng, chờ tín hiệu xác nhận"

    notes = []
    if adx4 < 20:
        notes.append("⚠️ ADX H4 thấp: thị trường thiếu xu hướng, dễ nhiễu")
    if rsi4 >= 70:
        notes.append("⚠️ RSI H4 quá mua")
    elif rsi4 <= 30:
        notes.append("⚠️ RSI H4 quá bán")
    vol = ""
    if y_range > 1.3 * atr_d:
        vol = " (hôm qua biến động mạnh)"
    elif y_range < 0.7 * atr_d:
        vol = " (hôm qua biến động yếu)"

    chg_txt = f" ({chg:+.2f}% / 24h)" if chg is not None else ""
    lines = [
        f"{icon} {cfg['label']}  {fmt(price)}{chg_txt}",
        f"Xu hướng: D1 {arrow(t_d)} · H4 {arrow(t_4)} · H1 {arrow(t_1)}",
        f"RSI H4 {rsi4:.0f} · ADX H4 {adx4:.0f} ({adx_label(adx4)})",
        f"Hôm qua: đỉnh {fmt(float(y['high']))} · đáy {fmt(float(y['low']))}",
        f"7 ngày: đỉnh {fmt(float(w['high'].max()))} · đáy {fmt(float(w['low'].min()))}",
        f"Biên độ TB 1 ngày ≈ {atr_d / price * 100:.1f}% (~{fmt(atr_d)}){vol}",
        f"➜ {bias}",
    ] + notes
    return "\n".join(lines), price


def fear_greed():
    try:
        r = requests.get("https://api.alternative.me/fng/?limit=1", timeout=15)
        r.raise_for_status()
        item = r.json()["data"][0]
        names = {"Extreme Fear": "Sợ hãi cực độ", "Fear": "Sợ hãi", "Neutral": "Trung lập",
                 "Greed": "Tham lam", "Extreme Greed": "Tham lam cực độ"}
        return f"😨 Fear & Greed (crypto): {item['value']} — {names.get(item['value_classification'], item['value_classification'])}"
    except Exception as e:  # noqa: BLE001
        print(f"  Không lấy được Fear & Greed: {type(e).__name__}")
        return None


def bot_status(prices):
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    if not st:
        return None
    total, n, opens = 0.0, 0, []
    for key, s in st.items():
        total += s.get("total_r", 0.0)
        n += s.get("n", 0)
        tr = s.get("trade")
        if tr:
            sym, tf = key.split("_")
            side = "BUY" if tr["dir"] == 1 else "SELL"
            extra = ""
            if sym in prices and tr.get("risk"):
                fr = tr["dir"] * (prices[sym] - tr["entry"]) / tr["risk"]
                extra = f" ({fr:+.2f}R tạm tính)"
            if tr.get("tp1_hit"):
                extra += " ✓TP1"
            opens.append(f"  • {sym} {tf} {side} @ {fmt(tr['entry'])}{extra}")
    head = f"🤖 Bot tín hiệu: {len(opens)} lệnh đang mở" if opens else "🤖 Bot tín hiệu: không có lệnh đang mở"
    out = [head] + opens + [f"Tổng R tích lũy: {total:+.2f}R · {n} lệnh đã đóng"]
    return "\n".join(out)


def send_telegram(text):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[CHƯA CÓ TOKEN - chỉ in ra màn hình]\n" + text + "\n")
        return True
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": text, "disable_web_page_preview": "true"}, timeout=20)
    except requests.RequestException as e:
        print(f"Gửi Telegram lỗi: {type(e).__name__}")
        return False
    if r.status_code != 200:
        print(f"Telegram trả về {r.status_code}: {r.text[:200]}")
        return False
    return True


def main():
    now_ms = int(time.time() * 1000)
    now = datetime.fromtimestamp(now_ms / 1000, VN)
    blocks, prices, failed = [], {}, 0
    for sym, cfg in SYMBOLS.items():
        print(f"== {sym}")
        try:
            text, price = analyze(sym, cfg, now_ms)
            blocks.append(text)
            prices[sym] = price
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  lỗi: {type(e).__name__}: {e}")
            blocks.append(f"⚪ {cfg['label']}: không lấy được dữ liệu sáng nay")

    parts = [f"📊 BÁO CÁO SÁNG {now.strftime('%d/%m/%Y')} · {now.strftime('%H:%M')} (giờ VN)"]
    parts += blocks
    fg = fear_greed()
    if fg:
        parts.append(fg)
    bs = bot_status(prices)
    if bs:
        parts.append(bs)
    parts.append("ℹ️ Nhận định theo quy tắc chỉ báo, không phải dự đoán hay lời khuyên đầu tư.")
    ok = send_telegram("\n\n".join(parts))
    if failed == len(SYMBOLS) or not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
