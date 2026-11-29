#!/usr/bin/env python3
"""
QFUTURE - Bản tin sáng gửi Telegram (7h sáng giờ Việt Nam).

Nội dung: tổng quan, xu hướng D1/H4/H1, RSI/ADX, đỉnh/đáy hôm qua và 7 ngày, biên độ,
góc nhìn QFUTURE, tâm lý Fear & Greed (crypto) và tình trạng bot tín hiệu (đọc state.json).
Đây là nhận định theo quy tắc chỉ báo, không phải dự đoán.
"""
import html
import json
import os
import re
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
    "BTC": {"binance": "BTCUSDT", "okx": "BTC-USDT", "name": "Bitcoin", "icon": "🟠"},
    "ETH": {"binance": "ETHUSDT", "okx": "ETH-USDT", "name": "Ethereum", "icon": "🔷"},
    "PAXG": {"binance": "PAXGUSDT", "okx": "PAXG-USDT", "name": "Vàng", "icon": "🥇"},
}
TF_MS = {"15m": 15 * 60_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
LIMITS = {"15m": 150, "1h": 300, "4h": 400, "1d": 400}
OKX_BAR = {"15m": "15m", "1h": "1H", "4h": "4H", "1d": "1D"}
LINE = "━━━━━━━━━━━━━━━"
WEEKDAYS = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ nhật"]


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
    """(hướng, đang hồi). 1 = tăng, -1 = giảm, 0 = chưa rõ. Cùng quy tắc lọc khung lớn của bot tín hiệu."""
    e1, e2, c = ema(df["close"], 50).iloc[-1], ema(df["close"], 200).iloc[-1], df["close"].iloc[-1]
    if e1 > e2 and c > e2:
        return 1, bool(c < e1)
    if e1 < e2 and c < e2:
        return -1, bool(c > e1)
    return 0, False


# ---------------------------------------------------------------- định dạng
def fmt(x):
    return f"{x:,.2f}"


def fmt_lv(x, price):
    """Mức giá trong bảng: bỏ số lẻ khi giá lớn để gọn trên điện thoại."""
    return f"{x:,.0f}" if price >= 1000 else f"{x:,.2f}"


def arrow(t):
    d, pullback = t
    sym = "▲" if d == 1 else ("▼" if d == -1 else "▬")
    return sym + ("↩" if pullback and d != 0 else "")


def adx_label(a):
    return "yếu" if a < 20 else ("vừa" if a < 30 else "mạnh")


def analyze(sym, cfg, now_ms):
    data = {tf: fetch(cfg, tf, now_ms) for tf in ("15m", "1h", "4h", "1d")}
    d15, d1h, d4h, d1d = data["15m"], data["1h"], data["4h"], data["1d"]
    if len(d1d) < 210 or len(d4h) < 210 or len(d1h) < 210 or len(d15) < 10:
        raise RuntimeError("không đủ nến để tính")

    price = float(d15["close"].iloc[-1])
    chg = (price / float(d15["close"].iloc[-97]) - 1) * 100 if len(d15) >= 97 else None
    trends = {"D1": trend(d1d), "H4": trend(d4h), "H1": trend(d1h)}
    score = 2 * trends["D1"][0] + 2 * trends["H4"][0] + trends["H1"][0]
    direction = 1 if score >= 3 else (-1 if score <= -3 else 0)
    aligned = sum(1 for t in trends.values() if direction != 0 and t[0] == direction)
    rsi4, adx4 = last_rsi(d4h), last_adx(d4h)
    atr_d = last_atr(d1d)
    y, w = d1d.iloc[-1], d1d.iloc[-7:]
    ratio = float(y["high"] - y["low"]) / atr_d
    return {
        "sym": sym, "cfg": cfg, "price": price, "chg": chg, "trends": trends,
        "direction": direction, "aligned": aligned, "rsi4": float(rsi4), "adx4": float(adx4),
        "atr_pct": atr_d / price * 100,
        "y_hi": float(y["high"]), "y_lo": float(y["low"]),
        "w_hi": float(w["high"].max()), "w_lo": float(w["low"].min()),
        "y_vol": "mạnh" if ratio > 1.3 else ("yếu" if ratio < 0.7 else "vừa"),
    }


def render_asset(a):
    cfg, p = a["cfg"], a["price"]
    if a["chg"] is None:
        chg_txt = ""
    else:
        chg_txt = f"  {'🔺' if a['chg'] >= 0 else '🔻'} {a['chg']:+.2f}% / 24h"
    t = a["trends"]
    rows = [
        f"Xu hướng  D1{arrow(t['D1'])} H4{arrow(t['H4'])} H1{arrow(t['H1'])}",
        f"RSI/ADX   {a['rsi4']:.0f} / {a['adx4']:.0f} ({adx_label(a['adx4'])}) · H4",
        f"Hôm qua   ▲{fmt_lv(a['y_hi'], p)} ▼{fmt_lv(a['y_lo'], p)}",
        f"7 ngày    ▲{fmt_lv(a['w_hi'], p)} ▼{fmt_lv(a['w_lo'], p)}",
        f"Biên độ   TB {a['atr_pct']:.1f}% · hôm qua {a['y_vol']}",
    ]
    weak = a["adx4"] < 20
    d = a["direction"]
    if d == 0:
        head, advice = "⚪ <b>Chưa rõ xu hướng</b>", "Đứng ngoài hoặc chờ tín hiệu xác nhận."
    elif d == 1:
        head = "🟢 <b>Nghiêng TĂNG" + (" yếu" if weak else "") + "</b>"
        advice = ("Thận trọng, tránh đuổi lệnh; ưu tiên canh BUY khi hồi." if weak
                  else "Ưu tiên BUY theo xu hướng, hạn chế SELL ngược chiều.")
    else:
        head = "🔴 <b>Nghiêng GIẢM" + (" yếu" if weak else "") + "</b>"
        advice = ("Thận trọng, tránh đuổi lệnh; ưu tiên canh SELL khi hồi." if weak
                  else "Ưu tiên SELL theo xu hướng, hạn chế BUY ngược chiều.")
    if d != 0:
        head += f" · đồng thuận {a['aligned']}/3 khung"
    out = [
        f"{cfg['icon']} <b>{a['sym']} · {html.escape(cfg['name'])}</b>",
        f"<b>{fmt(p)}</b>{chg_txt}",
        "<pre>" + "\n".join(rows) + "</pre>",
        head,
        f"↳ {advice}",
    ]
    if a["rsi4"] >= 70:
        out.append("⚠️ RSI H4 quá mua — dễ có nhịp điều chỉnh.")
    elif a["rsi4"] <= 30:
        out.append("⚠️ RSI H4 quá bán — dễ có nhịp hồi.")
    return "\n".join(out)


def overview(results, fg):
    ups = sum(1 for a in results if a["direction"] == 1)
    downs = sum(1 for a in results if a["direction"] == -1)
    flats = len(results) - ups - downs
    n = len(results)
    if downs == n:
        s = f"{n}/{n} mã nghiêng GIẢM"
    elif ups == n:
        s = f"{n}/{n} mã nghiêng TĂNG"
    elif flats == n:
        s = f"{n}/{n} mã chưa rõ xu hướng"
    else:
        parts = [f"{ups} tăng" if ups else "", f"{downs} giảm" if downs else "", f"{flats} chưa rõ" if flats else ""]
        s = "Phân hóa: " + " · ".join(p for p in parts if p)
    lines = [f"• {s}"]
    weak = sum(1 for a in results if a["adx4"] < 20)
    if weak >= 2:
        lines.append(f"• Lực xu hướng yếu ({weak}/{n} mã ADX H4 &lt; 20), dễ nhiễu")
    if fg:
        lines.append(f"• Tâm lý crypto: {html.escape(fg['vi'].lower())} ({fg['value']}/100)")
    return "<b>📌 NHỊP THỊ TRƯỜNG</b>\n" + "\n".join(lines)


def fear_greed():
    try:
        r = requests.get("https://api.alternative.me/fng/?limit=1", timeout=15)
        r.raise_for_status()
        item = r.json()["data"][0]
        names = {"Extreme Fear": "Sợ hãi cực độ", "Fear": "Sợ hãi", "Neutral": "Trung lập",
                 "Greed": "Tham lam", "Extreme Greed": "Tham lam cực độ"}
        return {"value": int(item["value"]),
                "vi": names.get(item["value_classification"], item["value_classification"])}
    except Exception as e:  # noqa: BLE001
        print(f"  Không lấy được Fear & Greed: {type(e).__name__}")
        return None


def render_fg(fg):
    v = fg["value"]
    filled = max(0, min(10, round(v / 10)))
    bar = "█" * filled + "░" * (10 - filled)
    out = ["<b>😨 TÂM LÝ THỊ TRƯỜNG</b>", f"Fear &amp; Greed  <code>{bar}</code> {v}/100", f"{html.escape(fg['vi'])}"]
    if v <= 24:
        out[-1] += " — dễ có nhịp hồi bất ngờ, hạn chế SELL đuổi."
    elif v >= 76:
        out[-1] += " — dễ có nhịp điều chỉnh, hạn chế BUY đuổi."
    return "\n".join(out)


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
                extra = f" ({tr['dir'] * (prices[sym] - tr['entry']) / tr['risk']:+.2f}R)"
            if tr.get("tp1_hit"):
                extra += " ✓TP1"
            opens.append(f"• {sym} {tf} {side} @ {fmt(tr['entry'])}{extra}")
    head = f"{len(opens)} lệnh đang mở" if opens else "Không có lệnh đang mở"
    return "\n".join(["<b>🤖 BOT QFUTURE</b>", head] + opens + [f"Tổng R tích lũy: {total:+.2f}R · {n} lệnh đã đóng"])


# ---------------------------------------------------------------- Telegram
def send_telegram(text):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[CHƯA CÓ TOKEN - chỉ in ra màn hình]\n" + text + "\n")
        return True
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        r = requests.post(url, data={"chat_id": chat, "text": text, "parse_mode": "HTML",
                                     "disable_web_page_preview": "true"}, timeout=20)
        if r.status_code == 400 and "parse" in r.text.lower():  # lỗi định dạng -> gửi bản chữ thường
            plain = html.unescape(re.sub(r"</?(b|i|code|pre)>", "", text))
            r = requests.post(url, data={"chat_id": chat, "text": plain, "disable_web_page_preview": "true"}, timeout=20)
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
    results, blocks, prices, failed = [], [], {}, 0
    for sym, cfg in SYMBOLS.items():
        print(f"== {sym}")
        try:
            a = analyze(sym, cfg, now_ms)
            results.append(a)
            blocks.append(render_asset(a))
            prices[sym] = a["price"]
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  lỗi: {type(e).__name__}: {e}")
            blocks.append(f"{cfg['icon']} <b>{sym} · {html.escape(cfg['name'])}</b>\nKhông lấy được dữ liệu sáng nay.")

    fg = fear_greed()
    header = (f"<b>⚡ QFUTURE · BẢN TIN SÁNG</b>\n"
              f"<i>{WEEKDAYS[now.weekday()]}, {now.strftime('%d/%m/%Y')} · {now.strftime('%H:%M')} (giờ VN)</i>")
    parts = [header]
    if results:
        parts.append(overview(results, fg))
    parts += blocks
    if fg:
        parts.append(render_fg(fg))
    bs = bot_status(prices)
    if bs:
        parts.append(bs)
    footer = ("<i>▲ tăng · ▼ giảm · ▬ chưa rõ · ↩ đang hồi\n"
              "Nhận định theo quy tắc chỉ báo, không phải dự đoán hay lời khuyên đầu tư.</i>\n"
              "— <b>QFUTURE Suite</b>")
    parts.append(footer)
    ok = send_telegram(f"\n{LINE}\n".join(parts))
    if failed == len(SYMBOLS) or not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
