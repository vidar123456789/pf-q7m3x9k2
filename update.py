"""Daglig uppdatering av 4-faktorportföljen: hämtar kurser från Yahoo Finance, räknar utvecklingen mot S&P 500 (SPY),
skriver docs/data.json (webbappen) och skickar en push-notis via ntfy.

Körs av GitHub Actions varje vardag efter USA-börsens stängning (se .github/workflows/daily.yml), eller lokalt:
    python update.py              (uppdaterar data.json, skickar notis om NTFY_TOPIC är satt och en ny handelsdag finns)
    python update.py --ingen-notis

Portföljen per period står i periods.json (skapas av QuantStrategy\\tools\\export_app.py vid varje ombalansering).
Köp-och-behåll inom varje period, perioderna kedjas ihop. Utdelningsjusterade stängningskurser.
Bara standardbiblioteket – inga paket behövs. Inte investeringsrådgivning.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PERIODS = ROOT / "periods.json"
CACHE = ROOT / "prices.csv"          # kurscache: Yahoo kan tappa historik, sparade kurser behålls
OUT = ROOT / "docs" / "data.json"
BENCH = "SPY"
PARTS = ["ROIC", "Momentum", "P/FCF", "Kvalitet"]
META: dict[str, dict] = {}                # Yahoo-metadata per ticker (börsens handelstider, senaste kurstid)


# ------------------------------------------------------------------------------------------------------- kurser
def yahoo(ticker: str, rng: str = "1y") -> dict[str, float]:
    """Utdelningsjusterade dagskurser {ÅÅÅÅ-MM-DD: kurs} från Yahoo. Tom dict om det misslyckas.
    Under pågående handel är dagens värde senaste kurs."""
    sym = ticker.replace(".", "-")
    for host in ("query1", "query2"):
        for attempt in range(3):
            try:
                url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval=1d"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                d = json.load(urllib.request.urlopen(req, timeout=20))["chart"]["result"][0]
                meta = d["meta"]
                META[ticker] = meta
                off = meta.get("gmtoffset", -18000)
                close = d["indicators"]["quote"][0]["close"]
                adj = d["indicators"].get("adjclose", [{}])[0].get("adjclose", close)
                out = {}
                for ts, a in zip(d["timestamp"], adj):
                    if a is not None:
                        out[dt.datetime.fromtimestamp(ts + off, dt.timezone.utc).date().isoformat()] = float(a)
                rt, rp = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
                if rt and rp:                             # dagens stapel kan sakna kurs mitt under handeln
                    day = dt.datetime.fromtimestamp(rt + off, dt.timezone.utc).date().isoformat()
                    if day not in out and (not out or day > max(out)):
                        out[day] = float(rp)
                return out
            except Exception:
                time.sleep(1 + 2 * attempt)
    return {}


def load_cache() -> dict[str, dict[str, float]]:
    c: dict[str, dict[str, float]] = {}
    if CACHE.exists():
        with CACHE.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                c.setdefault(r["ticker"], {})[r["dag"]] = float(r["kurs"])
    return c


def save_cache(c: dict[str, dict[str, float]]) -> None:
    with CACHE.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "dag", "kurs"])
        for t in sorted(c):
            for d in sorted(c[t]):
                w.writerow([t, d, f"{c[t][d]:.6f}"])


def prices(tickers: list[str]) -> tuple[dict[str, dict[str, float]], list[str]]:
    """Nya kurser har företräde; cachen fyller dagar Yahoo saknar. Returnerar (kurser, tickers som inte gick att hämta)."""
    cache = load_cache()
    failed = []
    for t in tickers:
        fresh = yahoo(t)
        if not fresh:
            failed.append(t)
        cache[t] = {**cache.get(t, {}), **fresh}
    save_cache(cache)
    return cache, failed


# ---------------------------------------------------------------------------------------------------- beräkning
HOLIDAYS = {"01-01", "07-04", "12-25"}                    # grov regel; räcker för en ungefärlig "nästa"-dag


def next_rebalance(snapshot: str) -> str:
    """Ungefärlig nästa ombalansering: första vardagen i månaden efter nästa månadsskifte (minst två veckor bort).
    Kan skrivas över med "nasta_ombalansering" i config.json."""
    cfg = ROOT / "config.json"
    if cfg.exists():
        v = json.loads(cfg.read_text(encoding="utf-8")).get("nasta_ombalansering")
        if v:
            return v
    d = dt.date.fromisoformat(snapshot[:10]) + dt.timedelta(days=14)
    d = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    while d.weekday() >= 5 or d.strftime("%m-%d") in HOLIDAYS:
        d += dt.timedelta(days=1)
    return d.isoformat()


def series(px: dict[str, float], days: list[str], start_price: float | None) -> list[float]:
    """Kurs per handelsdag; luckor fylls med föregående kurs. Saknas startdagen används startkursen från portföljen."""
    out, last = [], None
    for i, d in enumerate(days):
        v = px.get(d)
        if v is None:
            v = last if last is not None else (start_price if i == 0 else None)
        out.append(v)
        last = v if v is not None else last
    first = next((v for v in out if v is not None), None)
    return [first if v is None else v for v in out]


def compute(periods: list[dict], px: dict[str, dict[str, float]]) -> dict:
    spy_days = sorted(px[BENCH])
    first = periods[0]["start"]
    days_all = [d for d in spy_days if d >= first]
    cum_p, cum_s = 1.0, 1.0
    curve = []                                            # [dag, portfölj (kumulativ), SPY (kumulativ)]
    pers = []
    cur = None
    for i, per in enumerate(periods):
        end = periods[i + 1]["start"] if i + 1 < len(periods) else None
        days = [d for d in days_all if d >= per["start"] and (end is None or d <= end)]
        if len(days) < 1:
            continue
        hs = per["holdings"]
        rel = {}
        for h in hs:
            s = series(px.get(h["ticker"], {}), days, h.get("startkurs"))
            rel[h["ticker"]] = [v / s[0] for v in s] if s[0] else [1.0] * len(days)
        spy = series(px[BENCH], days, None)
        spy_rel = [v / spy[0] for v in spy]
        wsum = sum(h["vikt"] for h in hs)
        port = [sum(h["vikt"] * rel[h["ticker"]][k] for h in hs) / wsum for k in range(len(days))]
        for k, d in enumerate(days):
            if k == 0 and curve:
                continue                                  # periodens startdag = förra periodens slutdag
            curve.append([d, cum_p * port[k] - 1, cum_s * spy_rel[k] - 1])
        pers.append({"start": days[0], "slut": days[-1], "portfolj": port[-1] - 1, "spy": spy_rel[-1] - 1,
                     "pagaende": end is None, "snapshot": per.get("snapshot"),
                     "innehav": sorted(({"ticker": h["ticker"], "namn": h.get("namn", ""), "delar": h["delar"],
                                         "avk": round(rel[h["ticker"]][-1] - 1, 5),
                                         "bidrag": round(h["vikt"] / wsum * (rel[h["ticker"]][-1] - 1), 6)}
                                        for h in hs), key=lambda x: -x["avk"])})
        if end is None:
            prev = -2 if len(days) > 1 else -1
            holdings = []
            for h in hs:
                r = rel[h["ticker"]]
                last_px = px.get(h["ticker"], {})
                holdings.append({"ticker": h["ticker"], "namn": h.get("namn", ""), "delar": h["delar"],
                                 "vikt": h["vikt"] / wsum, "sedan": r[-1] - 1, "idag": r[-1] / r[prev] - 1,
                                 "bidrag": h["vikt"] / wsum * (r[-1] - 1),
                                 "kurs": last_px.get(days[-1]), "startkurs": h.get("startkurs"),
                                 "kurva": [round(v - 1, 5) for v in r],
                                 "saknas": not last_px.get(days[-1])})
            parts = {}
            for p in PARTS:
                xs = [rel[h["ticker"]][-1] for h in hs if p in h["delar"].split(" + ")]
                parts[p] = sum(xs) / len(xs) - 1 if xs else None
            cur = {"start": days[0], "innehav": sorted(holdings, key=lambda x: -x["sedan"]), "delar": parts,
                   "portfolj": port[-1] - 1, "spy": spy_rel[-1] - 1, "dagar": days,
                   "spy_kurva": [round(v - 1, 5) for v in spy_rel],
                   "snapshot": per.get("snapshot"),
                   "nasta_ombalansering": next_rebalance(per.get("snapshot") or days[0])}
        cum_p *= port[-1]
        cum_s *= spy_rel[-1]
    last, prev = curve[-1], (curve[-2] if len(curve) > 1 else [first, 0.0, 0.0])
    return {
        "uppdaterad": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
        "senaste_dag": last[0], "start": first,
        "sedan_start": {"portfolj": last[1], "spy": last[2]},
        "idag": {"portfolj": (1 + last[1]) / (1 + prev[1]) - 1, "spy": (1 + last[2]) / (1 + prev[2]) - 1},
        "kurva": [[d, round(p, 6), round(s, 6)] for d, p, s in curve],
        "perioder": pers, "aktuell": cur,
    }


def add_riskfree(data: dict, old: dict) -> None:
    """Lägger riskfri ränta (3-mån US T-bill, Yahoo ^IRX, årsränta som decimal) som 4:e värde i varje kurvrad,
    för Sharpekvoten i appen. Luckor fylls med föregående värde; misslyckas hämtningen används förra körningens värden."""
    irx = {d: v / 100 for d, v in yahoo("%5EIRX").items()}
    prev = {r[0]: r[3] for r in old.get("kurva", []) if len(r) > 3 and r[3] is not None}
    last = None
    for r in data["kurva"]:
        v = irx.get(r[0], prev.get(r[0]))
        last = v if v is not None else last
        r.append(round(last, 5) if last is not None else None)
    if data["kurva"] and data["kurva"][0][3] is None:     # början saknas: fyll bakåt med första kända värdet
        first = next((r[3] for r in data["kurva"] if r[3] is not None), None)
        for r in data["kurva"]:
            if r[3] is not None:
                break
            r[3] = first


# ------------------------------------------------------------------------------------------------------- notis
def pct(x: float, dec: int = 1) -> str:
    return f"{x * 100:+.{dec}f}".replace(".", ",").replace("-", "−") + " %"


def notify(data: dict, topic: str, url: str | None) -> None:
    t, s = data["idag"], data["sedan_start"]
    h = data["aktuell"]["innehav"]
    best = sorted(h, key=lambda x: -x["idag"])[:3]
    worst = sorted(h, key=lambda x: x["idag"])[:2]
    body = (f"I dag: portföljen {pct(t['portfolj'])}, S&P 500 {pct(t['spy'])}\n"
            f"Sedan start: {pct(s['portfolj'])} mot {pct(s['spy'])} "
            f"({pct(s['portfolj'] - s['spy'])}-enheter)\n"
            f"Bäst i dag: " + ", ".join(f"{x['ticker']} {pct(x['idag'])}" for x in best) + "\n"
            f"Sämst i dag: " + ", ".join(f"{x['ticker']} {pct(x['idag'])}" for x in worst))
    title = f"4-faktor {pct(t['portfolj'])} i dag ({data['senaste_dag']})"
    msg = {"topic": topic, "title": title, "message": body,
           "tags": ["chart_with_upwards_trend" if t["portfolj"] >= 0 else "chart_with_downwards_trend"]}
    if url:
        msg["click"] = url
    req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(msg).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    # ntfy.sh begränsar per IP-adress och GitHubs körmaskiner delar adresser: vid 429 försök igen en stund senare
    for wait in (20, 60, 120, 0):
        try:
            urllib.request.urlopen(req, timeout=20)
            print("Notis skickad.")
            return
        except urllib.error.HTTPError as e:
            if e.code != 429 or not wait:
                raise
            print(f"ntfy svarade 429, försöker igen om {wait} s")
            time.sleep(wait)


def market_open() -> bool:
    """Pågår ordinarie handel i USA just nu? (enligt Yahoos handelstider för SPY)"""
    reg = META.get(BENCH, {}).get("currentTradingPeriod", {}).get("regular", {})
    now = time.time()
    return bool(reg) and reg.get("start", 0) <= now < reg.get("end", 0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ingen-notis", action="store_true")
    ap.add_argument("--tvinga-notis", action="store_true", help="skicka även om ingen ny handelsdag finns (test)")
    ap.add_argument("--intradag", action="store_true",
                    help="körning under börsdagen: aldrig notis, skriv bara om kurserna ändrats")
    a = ap.parse_args()
    periods = json.loads(PERIODS.read_text(encoding="utf-8"))
    tickers = sorted({h["ticker"] for p in periods for h in p["holdings"]} | {BENCH})
    px, failed = prices(tickers)
    if not px.get(BENCH):
        raise SystemExit("Kunde inte hämta SPY – avbryter utan att ändra något.")
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    data = compute(periods, px)
    data["ej_hamtade"] = failed
    add_riskfree(data, old)
    data["intradag"] = market_open()                      # True = kurserna är från pågående handel, inte stängning
    rt = META.get(BENCH, {}).get("regularMarketTime")
    data["kurstid"] = (dt.datetime.fromtimestamp(rt, dt.timezone.utc).isoformat(timespec="minutes")
                       if rt else data["uppdaterad"])
    # notis_dag = senaste handelsdag som det skickats kvällsnotis för (intradagskörningar ändrar senaste_dag)
    data["notis_dag"] = old.get("notis_dag") or old.get("senaste_dag")
    s = data["sedan_start"]
    print(f"{data['senaste_dag']}{' (pågående handel)' if data['intradag'] else ''}: "
          f"i dag {pct(data['idag']['portfolj'])} (SPY {pct(data['idag']['spy'])}), "
          f"sedan start {pct(s['portfolj'])} (SPY {pct(s['spy'])})" + (f". Ej hämtade: {failed}" if failed else ""))
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if a.intradag:
        skip = ("uppdaterad", "kurstid", "notis_dag")
        if {k: v for k, v in data.items() if k not in skip} == {k: v for k, v in old.items() if k not in skip}:
            print("Inga nya kurser – data.json lämnas orörd.")
            return
    elif topic and not a.ingen_notis and (data["senaste_dag"] != data["notis_dag"] or a.tvinga_notis):
        try:
            notify(data, topic, os.environ.get("PAGE_URL", "").strip() or None)
            data["notis_dag"] = data["senaste_dag"]
        except Exception as e:                            # siffrorna sparas ändå; nästa kvällskörning försöker igen
            print(f"Notisen kunde inte skickas: {e}")
    elif topic and not a.ingen_notis:
        print("Ingen ny handelsdag – ingen notis.")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
