#!/usr/bin/env python3
"""
QFUTURE Suite -> bot Telegram.

Chuyển từ chỉ báo Pine Script "QFUTURE · Suite" sang Python.
Mỗi lần chạy (GitHub Actions gọi mỗi 15 phút):
  1. Lấy nến BTC, ETH, PAXG (khung 15m, 1h) từ sàn (Binance public, dự phòng OKX).
  2. Tính chỉ báo, xử lý các nến MỚI ĐÓNG kể từ lần chạy trước.
  3. Gửi Telegram: tín hiệu BUY/SELL, chạm TP1, kết quả cuối (TP2 / Trailing / BE / SL).
  4. Lưu trạng thái lệnh đang mở vào state.json.
"""
import copy
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

# ======================================================================
# CẤU HÌNH (người mới chỉ cần đổi ở đây nếu muốn)
# ======================================================================
SYMBOLS = {
    "BTC": {"binance": "BTCUSDT", "okx": "BTC-USDT", "label": "BTC/USDT"},
    "ETH": {"binance": "ETHUSDT", "okx": "ETH-USDT", "label": "ETH/USDT"},
    "PAXG": {"binance": "PAXGUSDT", "okx": "PAXG-USDT", "label": "PAXG/USDT (vàng)"},
}
TIMEFRAMES = ["15m", "1h"]  # khung báo tín hiệu

# Khung lớn dùng để lọc xu hướng
HTF_TREND = {"15m": "4h", "1h": "4h"}  # lọc cho Pullback (EMA50/200 khung 4h, như bản Pine)
HTF_HA = {"15m": "1h", "1h": "4h"}     # lọc cho HA Flow (bản Pine: 15m->1h; 1h->4h vì 1h->1h vô nghĩa)

# Tham số y hệt bản Pine
P = dict(
    use_pullback=True, use_haflow=True, use_htf=True,
    cooldown=3, atr_len=14,
    ema_m=50, ema_l=200, rsi_len=14, rsi_pb=45.0, pb_bars=5, touch_tol=0.3,
    sl_buf=0.2, sl_min=1.0, rr1_pb=1.5, rr2_pb=3.0,
    adx_len=14, adx_min=20.0, adx_rising=False,
    sl_mult_ha=1.5, rr1_ha=1.0, rr2_ha=3.0,
    tp1_pct=50.0, move_be=True, use_trail=True, trail_look=3, trail_buf=0.1,
)

# ======================================================================
TF_MS = {"15m": 15 * 60_000, "1h": 60 * 60_000, "4h": 4 * 60 * 60_000}
LIMITS = {"15m": 1000, "1h": 1000, "4h": 500}
OKX_BAR = {"15m": "15m", "1h": "1H", "4h": "4H"}
VN = timezone(timedelta(hours=7))
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")


# ======================================================================
# LẤY DỮ LIỆU
# ======================================================================
def fetch_binance(symbol, interval, limit):
    r = requests.get(
        "https://data-api.binance.vision/api/v3/klines",
        params={"symbol": symbol, "interval": interval, "limit": limit},
        timeout=20,
    )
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
        src = "binance"
    except Exception as e:  # noqa: BLE001
        print(f"  Binance lỗi ({e}); thử OKX...")
        df = fetch_okx(cfg["okx"], interval, LIMITS[interval])
        src = "okx"
    for col in df.columns:
        df[col] = pd.to_numeric(df[col])
    df["t"] = df["t"].astype("int64")
    df = df.drop_duplicates("t").sort_values("t").reset_index(drop=True)
    df = df[df["t"] + TF_MS[interval] <= now_ms].reset_index(drop=True)  # chỉ giữ nến đã đóng
    print(f"  {cfg['label']} {interval}: {len(df)} nến ({src})")
    return df


# ======================================================================
# CHỈ BÁO (khớp với Pine: RMA kiểu Wilder cho ATR / RSI / DMI)
# ======================================================================
def rma(x, n):
    x = np.asarray(x, float)
    out = np.full(len(x), np.nan)
    valid = np.where(~np.isnan(x))[0]
    if len(valid) == 0:
        return out
    s = valid[0]
    if len(x) - s < n:
        return out
    out[s + n - 1] = x[s:s + n].mean()
    for i in range(s + n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def htf_frame(df_h, tf, suffix):
    c = df_h["close"]
    e1, e2 = ema(c, P["ema_m"]), ema(c, P["ema_l"])
    trend = np.where((e1 > e2) & (c > e2), 1, np.where((e1 < e2) & (c < e2), -1, 0))
    return pd.DataFrame({
        "ct" + suffix: df_h["t"] + TF_MS[tf],  # thời điểm nến khung lớn ĐÓNG
        "trend" + suffix: trend,
        "hema" + suffix: e1.values,
        "hclose" + suffix: c.values,
    })


def build(df, trend_df, ha_df, tf):
    d = df.copy().reset_index(drop=True)
    n_ = len(d)
    o, h, l, c = (d[k].values for k in ("open", "high", "low", "close"))

    pc = d["close"].shift(1)
    tr = pd.concat([d["high"] - d["low"], (d["high"] - pc).abs(), (d["low"] - pc).abs()], axis=1).max(axis=1)
    d["atr"] = rma(tr.values, P["atr_len"])
    d["emaM"] = ema(d["close"], P["ema_m"])
    d["emaL"] = ema(d["close"], P["ema_l"])

    # RSI
    chg = d["close"].diff()
    ru = rma(chg.clip(lower=0).values, P["rsi_len"])
    rd = rma((-chg).clip(lower=0).values, P["rsi_len"])
    with np.errstate(divide="ignore", invalid="ignore"):
        rsi = np.where(rd == 0, 100.0, 100 - 100 / (1 + ru / rd))
    rsi = np.where(np.isnan(ru) | np.isnan(rd), np.nan, rsi)
    d["rsi"] = rsi

    # DMI / ADX
    upm, dnm = d["high"].diff().values, -d["low"].diff().values
    plus = np.where((upm > dnm) & (upm > 0), upm, 0.0)
    minus = np.where((dnm > upm) & (dnm > 0), dnm, 0.0)
    plus[0] = minus[0] = np.nan
    trur = rma(tr.values, P["adx_len"])
    with np.errstate(divide="ignore", invalid="ignore"):
        dip = 100 * rma(plus, P["adx_len"]) / trur
        dim = 100 * rma(minus, P["adx_len"]) / trur
        s = dip + dim
        adx = 100 * rma(np.abs(dip - dim) / np.where(s == 0, 1, s), P["adx_len"])
    d["adx"] = adx

    # Heikin Ashi
    hac = (o + h + l + c) / 4
    hao = np.empty(n_)
    hao[0] = (o[0] + c[0]) / 2
    for i in range(1, n_):
        hao[i] = (hao[i - 1] + hac[i - 1]) / 2
    hah = np.maximum(h, np.maximum(hao, hac))
    hal = np.minimum(l, np.minimum(hao, hac))
    ha_bull, ha_bear = hac > hao, hac < hao
    d["tl"] = pd.Series(hal).rolling(P["trail_look"]).min().values - d["atr"].values * P["trail_buf"]
    d["ts"] = pd.Series(hah).rolling(P["trail_look"]).max().values + d["atr"].values * P["trail_buf"]

    d["swl"] = d["low"].rolling(P["pb_bars"] + 1).min()
    d["swh"] = d["high"].rolling(P["pb_bars"] + 1).max()
    touch_up = (d["low"].rolling(P["pb_bars"]).min() <= d["emaM"] + d["atr"] * P["touch_tol"]).values
    touch_dn = (d["high"].rolling(P["pb_bars"]).max() >= d["emaM"] - d["atr"] * P["touch_tol"]).values

    # Khung lớn: lấy nến khung lớn ĐÃ ĐÓNG gần nhất tại thời điểm nến hiện tại mở
    d = pd.merge_asof(d, htf_frame(trend_df, HTF_TREND[tf], "1"), left_on="t", right_on="ct1")
    d = pd.merge_asof(d, htf_frame(ha_df, HTF_HA[tf], "2"), left_on="t", right_on="ct2")
    trend1 = d["trend1"].fillna(0).values
    h_up = np.full(n_, True) if not P["use_htf"] else (trend1 == 1)
    h_dn = np.full(n_, True) if not P["use_htf"] else (trend1 == -1)
    ha2_up = np.full(n_, True) if not P["use_htf"] else (d["hclose2"].values > d["hema2"].values)
    ha2_dn = np.full(n_, True) if not P["use_htf"] else (d["hclose2"].values < d["hema2"].values)

    rsi_v = d["rsi"].values
    rsi_prev = np.roll(rsi_v, 1)
    rsi_prev[0] = np.nan
    lvl = P["rsi_pb"]
    with np.errstate(invalid="ignore"):
        rsi_up = (rsi_v > lvl) & (rsi_prev <= lvl)
        rsi_dn = (rsi_v < 100 - lvl) & (rsi_prev >= 100 - lvl)
        adx_v = d["adx"].values
        adx_prev = np.roll(adx_v, 1)
        adx_prev[0] = np.nan
        adx_ok = (adx_v > P["adx_min"]) & ((not P["adx_rising"]) | (adx_v > adx_prev))
        emaM_v, emaL_v = d["emaM"].values, d["emaL"].values
        bear_prev = np.roll(ha_bear, 1)
        bear_prev[0] = False
        bull_prev = np.roll(ha_bull, 1)
        bull_prev[0] = False

        d["pB"] = P["use_pullback"] & (emaM_v > emaL_v) & (c > emaM_v) & touch_up & rsi_up & (c > o) & h_up
        d["pS"] = P["use_pullback"] & (emaM_v < emaL_v) & (c < emaM_v) & touch_dn & rsi_dn & (c < o) & h_dn
        d["hB"] = P["use_haflow"] & ha_bull & bear_prev & (c > emaM_v) & adx_ok & ha2_up
        d["hS"] = P["use_haflow"] & ha_bear & bull_prev & (c < emaM_v) & adx_ok & ha2_dn
    return d


# ======================================================================
# MÔ PHỎNG LỆNH (một lệnh tại một thời điểm, giống Pine)
# ======================================================================
def new_state(last_bar):
    return {"last_bar": int(last_bar), "trade": None, "last_sig": None, "total_r": 0.0, "n": 0}


def run_one(sym, tf, df, trend_df, ha_df, st):
    """Xử lý các nến mới (t > st['last_bar']). Trả về (danh sách sự kiện, state mới)."""
    st = copy.deepcopy(st)
    d = build(df, trend_df, ha_df, tf)
    T = d["t"].values
    O, H, L, C = d["open"].values, d["high"].values, d["low"].values, d["close"].values
    ATR, SWL, SWH, TL, TS = (d[k].values for k in ("atr", "swl", "swh", "tl", "ts"))
    pB, pS, hB, hS = (d[k].values for k in ("pB", "pS", "hB", "hS"))
    tf_ms = TF_MS[tf]
    pct = P["tp1_pct"] / 100.0
    events = []

    for i in range(len(d)):
        t = int(T[i])
        if t <= st["last_bar"]:
            continue
        base = {"sym": sym, "tf": tf, "bar_close": t + tf_ms}

        # ---- 1. quản lý lệnh đang mở ----
        tr_ = st["trade"]
        if tr_ and t > tr_["bar"]:
            is_b = tr_["dir"] == 1
            sl, entry, risk = tr_["sl"], tr_["entry"], tr_["risk"]
            hit_sl = (L[i] <= sl) if is_b else (H[i] >= sl)
            hit_tp1 = (H[i] >= tr_["tp1"]) if is_b else (L[i] <= tr_["tp1"])
            hit_tp2 = (H[i] >= tr_["tp2"]) if is_b else (L[i] <= tr_["tp2"])
            rr1 = abs(tr_["tp1"] - entry) / risk
            rr2 = abs(tr_["tp2"] - entry) / risk
            done, tp1_now, res_r, kind, exit_p = False, False, 0.0, "", 0.0

            if hit_sl:  # SL và TP cùng 1 nến: ưu tiên SL (thận trọng, như Pine)
                rem = ((sl - entry) if is_b else (entry - sl)) / risk
                if tr_["tp1_hit"]:
                    res_r = pct * rr1 + (1 - pct) * rem
                    kind = "TRAIL" if rem > 0.05 else ("BE" if rem >= -0.05 else "SL")
                else:
                    res_r, kind = rem, "SL"
                exit_p, done = sl, True
            else:
                if hit_tp1 and not tr_["tp1_hit"]:
                    tr_["tp1_hit"], tp1_now = True, True
                if hit_tp2:
                    tr_["tp1_hit"] = True
                    res_r = pct * rr1 + (1 - pct) * rr2
                    kind, exit_p, done = "TP2", tr_["tp2"], True
                if not done and tr_["tp1_hit"]:
                    new_sl = sl
                    if P["move_be"]:
                        new_sl = max(new_sl, entry) if is_b else min(new_sl, entry)
                    if P["use_trail"]:
                        new_sl = max(new_sl, TL[i]) if is_b else min(new_sl, TS[i])
                    tr_["sl"] = float(new_sl)
                if tp1_now and not done:
                    events.append({**base, "type": "tp1", "dir": tr_["dir"], "tp1": tr_["tp1"], "sl": tr_["sl"]})

            if done:
                st["total_r"] += res_r
                st["n"] += 1
                events.append({**base, "type": "close", "dir": tr_["dir"], "kind": kind, "res_r": float(res_r),
                               "exit": float(exit_p), "entry": entry, "total_r": st["total_r"], "n": st["n"]})
                st["trade"] = None

        # ---- 2. tín hiệu mới ----
        cd_ok = st["last_sig"] is None or (t - st["last_sig"]) / tf_ms > P["cooldown"]
        if st["trade"] is None and cd_ok:
            cnt_b, cnt_s = int(pB[i]) + int(hB[i]), int(pS[i]) + int(hS[i])
            d_ = 1 if (cnt_b > 0 and cnt_s == 0) else (-1 if (cnt_s > 0 and cnt_b == 0) else 0)
            atr = ATR[i]
            if d_ and not np.isnan(atr):
                src = 1 if (pB[i] if d_ == 1 else pS[i]) else 2  # ưu tiên Pullback > HA Flow
                conf = cnt_b if d_ == 1 else cnt_s
                entry = float(C[i])
                if src == 1:
                    if d_ == 1:
                        sl = min(SWL[i] - atr * P["sl_buf"], entry - atr * P["sl_min"])
                    else:
                        sl = max(SWH[i] + atr * P["sl_buf"], entry + atr * P["sl_min"])
                    r1, r2 = P["rr1_pb"], P["rr2_pb"]
                else:
                    sl = entry - d_ * atr * P["sl_mult_ha"]
                    r1, r2 = P["rr1_ha"], P["rr2_ha"]
                risk = abs(entry - sl)
                if risk > 0:
                    tp1, tp2 = entry + d_ * risk * r1, entry + d_ * risk * r2
                    st["trade"] = {"dir": d_, "src": src, "entry": entry, "sl": float(sl), "sl0": float(sl),
                                   "tp1": float(tp1), "tp2": float(tp2), "risk": float(risk),
                                   "tp1_hit": False, "bar": t}
                    st["last_sig"] = t
                    events.append({**base, "type": "signal", "dir": d_, "src": src, "conf": conf,
                                   "entry": entry, "sl": float(sl), "tp1": float(tp1), "tp2": float(tp2),
                                   "r1": r1, "r2": r2})
        st["last_bar"] = t
    return events, st


# ======================================================================
# TELEGRAM
# ======================================================================
def fmt(x):
    return f"{x:,.2f}"


def hhmm(ms):
    return datetime.fromtimestamp(ms / 1000, VN).strftime("%H:%M %d/%m")


def format_message(ev, now_ms):
    label = SYMBOLS[ev["sym"]]["label"]
    side = "BUY" if ev["dir"] == 1 else "SELL"
    head = f"{label} · {ev['tf']}"
    if ev["type"] == "signal":
        icon = "🟢" if ev["dir"] == 1 else "🔴"
        name = "Pullback" if ev["src"] == 1 else "HA Flow"
        star = " ★★ (2 phương pháp đồng thuận)" if ev["conf"] >= 2 else ""
        pct_sl = abs(ev["entry"] - ev["sl"]) / ev["entry"] * 100
        lag = max(0, round((now_ms - ev["bar_close"]) / 60000))
        warn = ""
        if lag * 60000 > TF_MS[ev["tf"]]:
            warn = "\n⚠️ Tín hiệu đến trễ, giá hiện tại có thể đã xa Entry — cân nhắc bỏ qua."
        return (
            f"{icon} {side} · {head}\n"
            f"Chiến lược: {name}{star}\n"
            f"Entry: {fmt(ev['entry'])}\n"
            f"SL: {fmt(ev['sl'])} ({pct_sl:.2f}%)\n"
            f"TP1: {fmt(ev['tp1'])} ({ev['r1']:g}R) · chốt {P['tp1_pct']:g}%\n"
            f"TP2: {fmt(ev['tp2'])} ({ev['r2']:g}R)\n"
            f"🕐 Nến đóng {hhmm(ev['bar_close'])} (giờ VN), trễ {lag} phút{warn}"
        )
    if ev["type"] == "tp1":
        return (
            f"🎯 TP1 · {head} ({side})\n"
            f"Đã chạm TP1 {fmt(ev['tp1'])}. Chốt {P['tp1_pct']:g}% vị thế.\n"
            f"SL dời về {fmt(ev['sl'])} (hòa vốn / trailing theo nến HA). Bot sẽ báo khi lệnh kết thúc."
        )
    names = {
        "TP2": "✅ Chạm TP2",
        "TRAIL": "✅ Thoát theo trailing (có lời)",
        "BE": "⚪ Phần còn lại về hòa vốn (BE)",
        "SL": "❌ Chạm SL",
    }
    sign = "+" if ev["res_r"] >= 0 else ""
    return (
        f"{names[ev['kind']]} · {head} ({side})\n"
        f"Giá thoát: {fmt(ev['exit'])} (Entry {fmt(ev['entry'])})\n"
        f"Kết quả lệnh: {sign}{ev['res_r']:.2f}R\n"
        f"Tổng từ khi bot chạy ({head}): {ev['total_r']:+.2f}R · {ev['n']} lệnh"
    )


def send_telegram(text):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[CHƯA CÓ TOKEN - chỉ in ra màn hình]\n" + text + "\n")
        return True
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat, "text": text, "disable_web_page_preview": "true"},
            timeout=20,
        )
    except requests.RequestException as e:
        print(f"Gửi Telegram lỗi: {type(e).__name__}")
        return False
    if r.status_code != 200:
        print(f"Telegram trả về {r.status_code}: {r.text[:200]}")
        return False
    return True


# ======================================================================
# CHẠY CHÍNH
# ======================================================================
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)


def main():
    if "--test" in sys.argv:
        ok = send_telegram("✅ QFUTURE bot: kết nối Telegram thành công!")
        sys.exit(0 if ok else 1)

    state = load_state()
    now_ms = int(time.time() * 1000)
    started, fetch_fail = [], 0

    for sym, cfg in SYMBOLS.items():
        print(f"== {sym}")
        try:
            data = {tf: fetch(cfg, tf, now_ms) for tf in ("15m", "1h", "4h")}
        except Exception as e:  # noqa: BLE001
            print(f"  Không lấy được dữ liệu {sym}: {e}")
            fetch_fail += 1
            continue
        for tf in TIMEFRAMES:
            key = f"{sym}_{tf}"
            try:
                df = data[tf]
                if len(df) < 300:
                    print(f"  {key}: quá ít nến ({len(df)}), bỏ qua")
                    continue
                if key not in state:  # lần đầu: chỉ đánh dấu mốc, không báo tín hiệu cũ
                    state[key] = new_state(df["t"].iloc[-1])
                    started.append(f"{cfg['label']} {tf}")
                    continue
                events, new_st = run_one(sym, tf, df, data[HTF_TREND[tf]], data[HTF_HA[tf]], state[key])
                if all(send_telegram(format_message(ev, now_ms)) for ev in events):
                    state[key] = new_st
                else:
                    print(f"  {key}: gửi lỗi, giữ nguyên trạng thái để thử lại lần sau")
            except Exception as e:  # noqa: BLE001
                print(f"  {key}: lỗi xử lý: {type(e).__name__}: {e}")

    if started:
        send_telegram("🚀 QFUTURE bot đã khởi động. Đang theo dõi: " + ", ".join(started)
                      + ".\nTừ giờ bot sẽ báo BUY/SELL, TP1, kết quả lệnh. (Không báo lại các tín hiệu cũ.)")
    save_state(state)
    if fetch_fail == len(SYMBOLS):
        sys.exit(1)


if __name__ == "__main__":
    main()
