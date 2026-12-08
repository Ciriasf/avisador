#!/usr/bin/env python3
"""
Avisador de pivotes por Telegram (réplica de la lógica del indicador v37, versión "La nuestra").
BTC/USDT en 1 hora: zigzag de 9 velas, TP 300 puntos, SL con Supertrend (1,5 / 10) +/- 50 puntos,
una sola operación a la vez, punto 🟢/🔴 según la tendencia en 4 horas y ⛔ si el MACD va en contra.

Uso:
  python avisador.py --prueba   -> manda un mensaje de prueba a Telegram
  python avisador.py            -> revisa una vez (para GitHub Actions o tareas programadas)
  python avisador.py --bucle    -> revisa cada 60 segundos (para probar en tu ordenador)

Necesita:  pip install requests   (en Windows, además: pip install tzdata)
Variables de entorno: TG_TOKEN (token del bot) y TG_CHAT (tu chat id).
"""
import os, sys, time, json
from bisect import bisect_right
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

# ---------------- AJUSTES (los mismos que el indicador para BTC en 1 hora) ----------------
SYMBOL = "BTCUSDT"
TF, HTF = "1h", "4h"
TF_MS, HTF_MS = 3600_000, 4 * 3600_000
ZZ = 9                  # ZigZag Length
TP_PTS = 300.0          # TP en puntos (BTC 1 hora)
BUF = 50.0              # margen del SL respecto a la línea del Supertrend
ST_LEN, ST_F = 10, 1.5  # Supertrend
UNA_A_LA_VEZ = True     # "La nuestra": no se abre otra mientras haya una abierta
ZONA = ZoneInfo("Europe/Madrid")
ESTADO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "estado.json")
BASES = ["https://api.binance.com", "https://data-api.binance.vision"]


# ---------------- DATOS ----------------
def velas(intervalo, limite=500):
    err = None
    for b in BASES:
        try:
            r = requests.get(f"{b}/api/v3/klines", timeout=15,
                             params={"symbol": SYMBOL, "interval": intervalo, "limit": limite})
            r.raise_for_status()
            return [dict(t=int(k[0]), o=float(k[1]), h=float(k[2]), l=float(k[3]), c=float(k[4]))
                    for k in r.json()]
        except Exception as e:
            err = e
    raise RuntimeError(f"No se pudo leer Binance: {err}")


# ---------------- INDICADORES ----------------
def supertrend(bars):
    """Igual que ta.supertrend(1.5, 10). Devuelve por vela: line, dir (-1 alcista, 1 bajista), bu y bd (banda opuesta)."""
    n = len(bars)
    tr = [bars[0]["h"] - bars[0]["l"]] + [
        max(bars[i]["h"] - bars[i]["l"], abs(bars[i]["h"] - bars[i - 1]["c"]), abs(bars[i]["l"] - bars[i - 1]["c"]))
        for i in range(1, n)]
    out = [None] * n
    atr = None
    for i in range(n):
        if i < ST_LEN - 1:
            continue
        atr = sum(tr[:ST_LEN]) / ST_LEN if i == ST_LEN - 1 else (atr * (ST_LEN - 1) + tr[i]) / ST_LEN
        hl2 = (bars[i]["h"] + bars[i]["l"]) / 2
        bu, bd = hl2 + ST_F * atr, hl2 - ST_F * atr
        up, lo = bu, bd
        if out[i - 1] is None:
            d = 1
        else:
            p = out[i - 1]
            pc = bars[i - 1]["c"]
            lo = bd if (bd > p["lo"] or pc < p["lo"]) else p["lo"]
            up = bu if (bu < p["up"] or pc > p["up"]) else p["up"]
            if p["line"] == p["up"]:
                d = -1 if bars[i]["c"] > up else 1
            else:
                d = 1 if bars[i]["c"] < lo else -1
        out[i] = dict(up=up, lo=lo, dir=d, line=lo if d == -1 else up, bu=bu, bd=bd)
    return out


def macd_hist(bars):
    def ema(v, n):
        k, e, o = 2 / (n + 1), None, []
        for x in v:
            e = x if e is None else x * k + e * (1 - k)
            o.append(e)
        return o
    c = [b["c"] for b in bars]
    m = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    h = [None] * len(m)
    for i in range(8, len(m)):
        h[i] = m[i] - sum(m[i - 8:i + 1]) / 9
    return h


def pivotes(bars):
    """Zigzag como el indicador: devuelve los giros (señales) con su nivel de entrada."""
    trend, out = 1, []
    for i in range(ZZ, len(bars)):
        w = bars[i - ZZ + 1:i + 1]
        sube = bars[i]["h"] >= max(x["h"] for x in w)
        baja = bars[i]["l"] <= min(x["l"] for x in w)
        nuevo = trend
        if trend == 1 and baja:
            nuevo = -1
        elif trend == -1 and sube:
            nuevo = 1
        if nuevo != trend:
            prev = bars[i - ZZ + 1:i]  # las 8 velas anteriores
            if nuevo == -1:
                out.append(dict(i=i, side="SHORT", entry=min(x["l"] for x in prev)))
            else:
                out.append(dict(i=i, side="LONG", entry=max(x["h"] for x in prev)))
        trend = nuevo
    return out


# ---------------- OPERACIÓN ----------------
def arma(s, bars, st, hist, htf, hst):
    """TP, SL y punto de la señal, usando solo lo que se sabe al entrar (vela anterior ya cerrada)."""
    i, entry, largo = s["i"], s["entry"], s["side"] == "LONG"
    p = st[i - 1]
    if largo:
        fin = p["dir"] < 0 and p["line"] < entry
        sl = p["line"] - BUF if fin else min(p["bd"] - BUF, entry - BUF)
        tp = entry + TP_PTS
        macd_mal = not (hist[i - 1] > hist[i - 2])
    else:
        fin = p["dir"] > 0 and p["line"] > entry
        sl = p["line"] + BUF if fin else max(p["bu"] + BUF, entry + BUF)
        tp = entry - TP_PTS
        macd_mal = not (hist[i - 1] < hist[i - 2])
    # tendencia en 4 h: última vela de 4 h ya cerrada cuando se abre esta vela
    k = bisect_right([b["t"] for b in htf], bars[i]["t"] - HTF_MS) - 1
    hdir = hst[k]["dir"] if k >= 0 and hst[k] else 0
    a_favor = hdir < 0 if largo else hdir > 0
    punto = "⛔" if macd_mal else ("🟢" if a_favor else "🔴")
    return dict(side=s["side"], entry=entry, tp=tp, sl=sl, sl_ini=sl, fin=fin, fin_ini=fin,
                t=bars[i]["t"], punto=punto)


def sigue(tr, bars, st):
    """Repite la operación vela a vela: (resultado, SL actual). Solo velas cerradas."""
    largo = tr["side"] == "LONG"
    sl, fin = tr["sl_ini"], tr["fin_ini"]
    en, tp = tr["entry"], tr["tp"]
    ts = [b["t"] for b in bars]
    if tr["t"] not in ts:
        return None, sl
    for j in range(ts.index(tr["t"]), len(bars) - 1):
        b = bars[j]
        hi, lo = (b["c"], b["c"]) if b["t"] == tr["t"] else (b["h"], b["l"])  # vela de la señal: por su cierre
        tp_hit = hi >= tp if largo else lo <= tp
        sl_hit = lo <= sl if largo else hi >= sl
        if tp_hit and sl_hit:
            return "⚠️ dudosa (TP y SL en la misma vela)", sl
        if tp_hit:
            return "✅ TP alcanzado", sl
        if sl_hit:
            return "❌ SL alcanzado", sl
        s = st[j]
        if not fin and s:
            if largo and s["dir"] < 0 and s["line"] < en:
                sl, fin = s["line"] - BUF, True
            elif not largo and s["dir"] > 0 and s["line"] > en:
                sl, fin = s["line"] + BUF, True
    return None, sl


# ---------------- AVISOS Y ESTADO ----------------
def aviso(txt):
    print(txt, "\n")
    tok, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT")
    if not tok or not chat:
        print("(falta TG_TOKEN o TG_CHAT: no se envió a Telegram)")
        return
    r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                      data={"chat_id": chat, "text": txt}, timeout=15)
    if not r.ok:
        print("Telegram respondió:", r.status_code, r.text)


def cargar():
    try:
        with open(ESTADO) as f:
            return json.load(f)
    except Exception:
        return {}


def guardar(s):
    with open(ESTADO, "w") as f:
        json.dump(s, f)


def fmt(x):
    return f"{x:,.2f}"


def hora(ms):
    return datetime.fromtimestamp(ms / 1000, ZONA).strftime("%H:%M")


def revisar():
    bars, htf = velas(TF), velas(HTF)
    st, hst, hist = supertrend(bars), supertrend(htf), macd_hist(bars)
    s = cargar()

    # 1) seguimiento de la operación abierta
    tr = s.get("abierta")
    if tr:
        res, sl = sigue(tr, bars, st)
        if res:
            aviso(f"{res}\n{tr['side']} {SYMBOL} {TF}\nEntrada {fmt(tr['entry'])} | TP {fmt(tr['tp'])} | SL {fmt(sl)}")
            s["abierta"] = None
        elif abs(sl - tr["sl"]) > 1e-9:
            tr["sl"] = sl
            aviso(f"🔧 SL actualizado ({tr['side']} {SYMBOL} {TF})\nNuevo SL (real): {fmt(sl)}\nEntrada {fmt(tr['entry'])} | TP {fmt(tr['tp'])}")

    # 2) señales nuevas (la vela en formación o la anterior, por si el script llega tarde)
    for sg in pivotes(bars):
        if sg["i"] < len(bars) - 2 or bars[sg["i"]]["t"] <= s.get("ultima", 0) or sg["i"] < 40:
            continue
        s["ultima"] = bars[sg["i"]]["t"]
        if UNA_A_LA_VEZ and s.get("abierta"):
            print(f"Señal {sg['side']} ignorada: hay una operación abierta.")
            continue
        o = arma(sg, bars, st, hist, htf, hst)
        o["sl_ini"], o["fin_ini"] = o["sl"], o["fin"]
        s["abierta"] = o
        dsl, dtp = abs(o["sl"] - o["entry"]), abs(o["tp"] - o["entry"])
        aviso(f"{'🟩' if o['side'] == 'LONG' else '🟥'} {o['side']} {SYMBOL} {TF} {o['punto']}\n"
              f"Entrada {fmt(o['entry'])} (hora {hora(o['t'])})\n"
              f"TP {fmt(o['tp'])} ({dtp:.0f} pts)\n"
              f"SL {'' if o['fin'] else '~'}{fmt(o['sl'])} ({dsl:.0f} pts)")
    print(datetime.now(ZONA).strftime("%H:%M"), "revisado, precio", bars[-1]["c"], "| operación abierta:", bool(s.get("abierta")))
    guardar(s)


if __name__ == "__main__":
    if "--prueba" in sys.argv:
        aviso("✅ Prueba del avisador: si lees esto, Telegram funciona.")
    elif "--bucle" in sys.argv:
        while True:
            try:
                revisar()
            except Exception as e:
                print("Error:", e)
            time.sleep(60)
    else:
        revisar()
