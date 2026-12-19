# 4-faktorportföljen – app och daglig notis

Webbapp (läggs till på hemskärmen, ingen App Store) och push-notis via ntfy varje vardag efter USA-börsens stängning.
GitHub Actions hämtar kurserna från Yahoo Finance, räknar utvecklingen mot S&P 500 (SPY), uppdaterar sidan och skickar
notisen. Inte investeringsrådgivning.

| Fil | Vad |
|---|---|
| `periods.json` | Innehav, vikter och startkurser per period (skapas av `QuantStrategy\tools\export_app.py`) |
| `update.py` | Hämtar kurser, skriver `docs/data.json`, skickar notis (bara standardbiblioteket) |
| `prices.csv` | Kurscache – Yahoo kan tappa historik |
| `docs/` | Webbappen (GitHub Pages) |
| `.github/workflows/daily.yml` | Schema: 21:45 UTC måndag–fredag |

## Engångsinstallation

1. **Skapa förrådet.** På github.com: *New repository*, välj ett namn som är svårt att gissa
   (t.ex. `pf-7k2q`), **Public** (krävs för gratis GitHub Pages), skapa.
2. **Ladda upp filerna.** *Add file → Upload files*, dra in allt i den här mappen
   (`update.py`, `periods.json`, `prices.csv`, `README.md`, mapparna `docs` och `.github`), *Commit changes*.
   Kontrollera att `.github/workflows/daily.yml` kom med – annars: *Add file → Create new file*, skriv
   `.github/workflows/daily.yml` som namn och klistra in innehållet.
3. **Slå på sidan.** *Settings → Pages → Build and deployment*: Source *Deploy from a branch*, Branch `main`,
   mapp `/docs`, *Save*. Adressen blir `https://<användarnamn>.github.io/<förråd>/`.
4. **Notiskanalen.** *Settings → Secrets and variables → Actions*:
   - fliken *Secrets* → *New repository secret*: namn `NTFY_TOPIC`, värde = kanalnamnet
     (står i `QuantStrategy\borsdata\ntfy_kanal.txt`).
   - fliken *Variables* → *New repository variable*: namn `PAGE_URL`, värde = sidans adress från steg 3.
5. **Testa.** *Actions → Daglig uppdatering → Run workflow*. Efter någon minut är sidan uppdaterad.
   (Notis skickas bara när en ny handelsdag finns jämfört med förra körningen.)

## På telefonen (du och din pappa)

- **Notis:** installera appen *ntfy* (App Store / Google Play), tryck *+* / *Subscribe to topic*, skriv kanalnamnet.
  På iPhone: tillåt notiser.
- **App:** öppna sidans adress i Safari (iPhone) eller Chrome (Android) → *Dela → Lägg till på hemskärmen*
  (Android: ⋮ → *Lägg till på startskärmen*).

## Vid varje ombalansering

```
.venv\Scripts\python.exe tools\borsdata_portfolio.py      (i QuantStrategy, som vanligt)
.venv\Scripts\python.exe tools\export_app.py
```
Ladda sedan upp den nya `periods.json` till förrådet (*Add file → Upload files*, ersätt filen).
Sidan räknas om direkt och den nya perioden kedjas till de tidigare.

## Bra att veta

- Sidan och förrådet är publika för den som har adressen. De visar innehav och procent, inga belopp.
- Kanalnamnet fungerar som lösenord för notiserna – dela det bara med de som ska få dem.
- Yahoo Finance är en inofficiell källa. Saknas en kurs används den senast sparade.
- GitHub kan starta schemalagda körningar en stund efter angiven tid.
