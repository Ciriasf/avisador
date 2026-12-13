#!/usr/bin/env python3
"""
Avisador por Telegram del indicador "EZE KTM V1" (BTC/USDT en 15 minutos y en 1 hora).

Avisa de:
  - COMPRA / VENTA: el Supertrend (factor 3, periodo 10) gira y el RSI(14) ha estado del lado
    contrario al nivel 50 en alguna de las últimas 3 velas. Solo con la vela cerrada (como el indicador).
  - Línea azul nueva: el zigzag de 9 velas cambia de dirección (se avisa al romperse el nivel).

No incluye el Radius Trend (depende de cuántas velas tenga cargadas TradingView y no sale igual fuera de él).
Este indicador no tiene TP ni SL, así que los avisos no los llevan.

Uso:
  python3 avisador_ktm.py --prueba     -> manda un mensaje de prueba a Telegram
  python3 avisador_ktm.py --historial  -> lista las últimas señales (no envía nada)
  python3 avisador_ktm.py              -> revisa una vez
  python3 avisador_ktm.py --bucle      -> revisa cada 60 segundos

Variables de entorno: TG_TOKEN (token del bot) y TG_CHAT (tu chat id).
"""
import os, sys, time, json
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

# ---------------- AJUSTES ----------------
SYMBOL = "BTCUSDT"
TEMPORALIDADES = {"15m": 15 * 60_000, "1h": 60 * 60_000}   # nombre en Binance -> duración en ms
AVISAR_COMPRA_VENTA = True    # señales COMPRA / VENTA del indicador
AVISAR_ZIGZAG = True          # línea azul nueva (en 15 minutos salen muchas: ponlo en False si molesta)
ST_LEN, ST_F = 10, 3.0        # Supertrend
RSI_LEN, RSI_WIN, RSI_MID = 14, 3, 50.0
ZZ = 9                        # ZigZag Length
ZONA = ZoneInfo("Europe/Madrid")
ESTADO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "estado_ktm.json")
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
def supertrend(bars, length, factor):
    """Igual que ta.supertrend. dir: -1 alcista, 1 bajista."""
    n = len(bars)
    tr = [bars[0]["h"] - bars[0]["l"]] + [
        max(bars[i]["h"] - bars[i]["l"], abs(bars[i]["h"] - bars[i - 1]["c"]), abs(bars[i]["l"] - bars[i - 1]["c"]))
        for i in range(1, n)]
    out = [None] * n
    atr = None
    for i in range(n):
        if i < length - 1:
            continue
        atr = sum(tr[:length]) / length if i == length - 1 else (atr * (length - 1) + tr[i]) / length
        hl2 = (bars[i]["h"] + bars[i]["l"]) / 2
        bu, bd = hl2 + factor * atr, hl2 - factor * atr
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
        out[i] = dict(up=up, lo=lo, dir=d, line=lo if d == -1 else up)
    return out


def rsi(bars, n=RSI_LEN):
    """Igual que ta.rsi (media RMA de ganancias y pérdidas)."""
    c = [b["c"] for b in bars]
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = [0.0] + [max(c[i] - c[i - 1], 0.0) for i in range(1, len(c))]
    p = [0.0] + [max(c[i - 1] - c[i], 0.0) for i in range(1, len(c))]
    ag, al = sum(g[1:n + 1]) / n, sum(p[1:n + 1]) / n
    for i in range(n, len(c)):
        if i > n:
            ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + p[i]) / n
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def senales_ktm(cerradas):
    """COMPRA / VENTA del indicador, sobre velas cerradas."""
    st, r, out = supertrend(cerradas, ST_LEN, ST_F), rsi(cerradas), []
    for i in range(RSI_WIN + 1, len(cerradas)):
        a, b = st[i - 1], st[i]
        w = r[i - RSI_WIN + 1:i + 1]
        if a is None or b is None or any(x is None for x in w):
            continue
        if a["dir"] > 0 and b["dir"] < 0 and min(w) < RSI_MID:
            out.append(dict(i=i, side="COMPRA", line=b["line"], rsi=min(w)))
        elif a["dir"] < 0 and b["dir"] > 0 and max(w) > RSI_MID:
            out.append(dict(i=i, side="VENTA", line=b["line"], rsi=max(w)))
    return out


def pivotes(bars):
    """Línea azul: giros del zigzag, con el nivel que se rompe."""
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
            prev = bars[i - ZZ + 1:i]
            if nuevo == -1:
                out.append(dict(i=i, side="baja", nivel=min(x["l"] for x in prev)))
            else:
                out.append(dict(i=i, side="sube", nivel=max(x["h"] for x in prev)))
        trend = nuevo
    return out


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


def fecha(ms):
    return datetime.fromtimestamp(ms / 1000, ZONA).strftime("%d/%m %H:%M")


def revisar_tf(tf, ms, est):
    bars = velas(tf)
    cerradas = bars[:-1]  # la última vela está en formación
    if AVISAR_COMPRA_VENTA:
        for sg in senales_ktm(cerradas):
            t = cerradas[sg["i"]]["t"]
            if sg["i"] < len(cerradas) - 2 or t <= est.get("cv", 0):
                continue
            est["cv"] = t
            compra = sg["side"] == "COMPRA"
            aviso(f"{'🟩' if compra else '🟥'} {sg['side']} {SYMBOL} {tf}\n"
                  f"Vela cerrada a las {hora(t + ms)} (Madrid)\n"
                  f"Precio de cierre {fmt(cerradas[sg['i']]['c'])}\n"
                  f"Supertrend {fmt(sg['line'])} · RSI {'mín' if compra else 'máx'} {sg['rsi']:.1f}")
    if AVISAR_ZIGZAG:
        for sg in pivotes(bars):
            t = bars[sg["i"]]["t"]
            if sg["i"] < 40 or sg["i"] < len(bars) - 2 or t <= est.get("zz", 0):
                continue
            est["zz"] = t
            aviso(f"🔵 Línea azul nueva {SYMBOL} {tf}\n"
                  f"El zigzag gira a la {sg['side']} (rompe {fmt(sg['nivel'])})\n"
                  f"Vela de las {hora(t)} (Madrid)")
    print(datetime.now(ZONA).strftime("%H:%M"), tf, "revisado, precio", bars[-1]["c"])


def revisar():
    s = cargar()
    for tf, ms in TEMPORALIDADES.items():
        try:
            revisar_tf(tf, ms, s.setdefault(tf, {}))
        except Exception as e:
            print(tf, "Error:", e)
    guardar(s)


def historial():
    """Lista las últimas señales (no envía nada), para compararlas con TradingView."""
    for tf, ms in TEMPORALIDADES.items():
        bars = velas(tf)
        cerradas = bars[:-1]
        print(f"=== {SYMBOL} {tf} (hora de Madrid) ===")
        print("COMPRA / VENTA (cierre de la vela de la señal):")
        for sg in senales_ktm(cerradas)[-5:]:
            b = cerradas[sg["i"]]
            print(f"  {fecha(b['t'])}  {sg['side']:<6}  cierre {fmt(b['c'])}  RSI {sg['rsi']:.1f}")
        print("Línea azul (giros del zigzag):")
        for sg in [x for x in pivotes(bars) if x["i"] >= 40][-5:]:
            print(f"  {fecha(bars[sg['i']]['t'])}  gira a la {sg['side']:<5}  nivel {fmt(sg['nivel'])}")
        print()


if __name__ == "__main__":
    if "--historial" in sys.argv:
        historial()
    elif "--prueba" in sys.argv:
        aviso("✅ Prueba del avisador KTM: si lees esto, Telegram funciona.")
    elif "--bucle" in sys.argv:
        while True:
            try:
                revisar()
            except Exception as e:
                print("Error:", e)
            time.sleep(60)
    else:
        revisar()
