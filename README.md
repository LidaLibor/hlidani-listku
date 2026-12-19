# Hlídač lístků Cinema City Praha Flora — Duna IMAX

Automaticky každých **5 minut** kontroluje dostupné IMAX projekce filmu **Duna: část třetí** (`8105s2r`) v **Cinema City Praha Flora** (`1052`), od **1. 1. 2027** dále, v čase **16:00–20:00** (libovolný jazyk).

Hledá **6 míst vedle sebe v 8. řadě** (od středu — ideálně `17–22` — směrem ke krajům) a při nálezu pošle upozornění na **Telegram** s přímým odkazem na nákup jako host.

> Automatickou platbu/nákup skript nedělá (platební brána, 3DS a podmínky kina). Pošle okamžitou zprávu s odkazem, kde lístky hned dokončíš ručně.

## 1. Nastavení Telegram upozornění

1. V Telegramu napiš botovi **@BotFather**, pošli `/newbot`, pojmenuj bota a zkopíruj **token** (vypadá jako `123456789:ABC...`).
2. Najdi si v Telegramu svého nového bota a klikni na **Start** (pošli mu aspoň jednu zprávu).
3. Zjisti své **chat ID**:
   - otevři v prohlížeči `https://api.telegram.org/botTVUJ_TOKEN/getUpdates` a najdi `"chat":{"id":...}`, nebo
   - napiš botovi `@userinfobot`.
4. Vyplň hodnoty do [config.json](config.json) (pole `telegram_bot_token` a `telegram_chat_id`), **nebo** je nastav jako proměnné prostředí `TELEGRAM_BOT_TOKEN` a `TELEGRAM_CHAT_ID`.

Ověření Telegramu:

```powershell
python watcher.py --test-telegram
```

## 2. Spuštění hlídání

- **Nejjednodušší:** dvojklik na `start_watcher.bat` (běží pořád a kontroluje každých 5 minut).
- **Z terminálu:**
  ```powershell
  python watcher.py
  ```
- **Jednorázová kontrola bez posílání zpráv:**
  ```powershell
  python watcher.py --once --dry-run
  ```
- **Ověření živého API na prosincových termínech (test):**
  ```powershell
  python watcher.py --once --dry-run --date-from 2026-12-20 --date-to 2026-12-30 --seat-count 2
  ```

## 3. Co všechno skript hlídá

- Nové termíny od `2027-01-01` (Cinema City zveřejňuje nový program každé úterý).
- Pouze IMAX sál a začátek projekce **16:00–20:00**.
- Libovolný jazyk (titulky i dabing).
- Automaticky přeskakuje projekce s chybou `TICKETING_ENDED` nebo vyprodané.
- Neopakuje stejné upozornění každých 5 minut (`state.json`), ale **pošle nové**, pokud se uvolní blok blíž ke středu (např. místo `1–6` se objeví `17–22`) nebo když se blok vrátí do prodeje.
- Přeskakuje místa pro vozíčkáře (`exclude_wheelchair: true`) a nepočítá sedadla oddělená uličkou.
- Loguje do `watcher.log`.

## 4. Běh na GitHub Actions (PC může být vypnuté)

1. Na GitHubu otevři **Settings → Secrets and variables → Actions → New repository secret**.
2. Přidej dva secrety (hodnoty zkopíruj ze svého lokálního `config.json`):
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
3. Přidej workflow soubor `.github/workflows/watcher.yml` (přes **Actions → set up a workflow yourself**, nebo **Add file → Create new file** se jménem `.github/workflows/watcher.yml` — obsah máš lokálně v `.github/workflows/watcher.yml`).
4. Otevři záložku **Actions → Cinema City Ticket Watcher → Run workflow**:
   - Pro rychlý test Telegramu zaškrtni `test_telegram = true`.
   - Pro test živého hledání na prosinci nech `test_telegram = false` a vyplň `date_from = 2026-12-20`, `seat_count = 2`.
   - Pro ostré hlídání od ledna (běží automaticky podle `cron`) jen sleduj, že run zezelená (pokud by Cinema City blokovalo datacentrovou IP z GitHubu chybou HTTP 403, run zčervená).

*(Do repozitáře se nikdy neukládá tvůj Telegram token — `config.json` na GitHubu má prázdné hodnoty a tokeny se berou jen z GitHub Secrets. Stav upozornění `state.json` si workflow samo uloží pouze tehdy, když pošle nové upozornění.)*

## 5. Spuštění na pozadí ve Windows (Plánovač úloh)

Pokud nechceš mít otevřené okno příkazového řádku, otevři **Plánovač úloh (Task Scheduler)** → *Vytvořit základní úlohu*:
- **Spouštěč:** Při přihlášení
- **Akce:** Spustit program `pythonw.exe` (nebo `python.exe`), argumenty `"watcher.py"`, spouštět v `c:\Users\lbene\.antigravity\hlidani listku`.

## 6. Úprava parametrů (`config.json`)

| Pole | Význam | Výchozí |
|---|---|---|
| `date_from` / `date_to` | Rozsah dat (`YYYY-MM-DD`, `null` = bez horního limitu) | `"2027-01-01"` / `null` |
| `time_from` / `time_to` | Časové okno začátku projekce | `"16:00"` / `"20:00"` |
| `target_row` | Číslo řady | `8` |
| `center_seat` | Střed řady (pro 38 sedadel `1–38` je mezi 19 a 20) | `19.5` |
| `seat_count` | Počet míst vedle sebe | `6` |
| `max_center_distance` | Max. vzdálenost středu bloku od `center_seat` (`null` = celá řada) | `null` |
| `poll_interval_seconds` | Interval kontroly v sekundách | `300` (5 min) |
