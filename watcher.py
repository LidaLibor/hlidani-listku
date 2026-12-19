from __future__ import annotations

import argparse
import html
import http.cookiejar
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, time as dt_time
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"
DEFAULT_STATE_PATH = BASE_DIR / "state.json"
DEFAULT_LOG_PATH = BASE_DIR / "watcher.log"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

CZECH_WEEKDAYS = ("Po", "Út", "St", "Čt", "Pá", "So", "Ne")

DATES_URL_TEMPLATE = (
    "https://www.cinemacity.cz/cz/data-api-service/v1/quickbook/10101/"
    "dates/in-cinema/{cinema_id}/until/{until_date}?attr=&lang=cs_CZ"
)
EVENTS_URL_TEMPLATE = (
    "https://www.cinemacity.cz/cz/data-api-service/v1/quickbook/10101/"
    "film-events/in-cinema/{cinema_id}/at-date/{date}?attr=&lang=cs_CZ"
)
ORDER_URL_TEMPLATE = "https://tickets.cinemacity.cz/order/{presentation_id}?lang=cs"
PRESENTATION_URL_TEMPLATE = (
    "https://tickets.cinemacity.cz/api/presentations/{presentation_id}?referralMiniSiteId=0"
)
SEATPLAN_URL_TEMPLATE = (
    "https://tickets.cinemacity.cz/api/seats/seatplanV2?venueId={venue_id}&seatplanId={seatplan_id}"
)
SEATS_STATUS_URL_TEMPLATE = (
    "https://tickets.cinemacity.cz/api/seats/seats-statusV2"
    "?presentationId={presentation_id}&venueTypeId={venue_type_id}&isReserved=1"
)


@dataclass(frozen=True)
class SeatInfo:
    key: str
    area_id: str
    row_key: str
    row_label: str
    col_key: int
    label: str
    numeric_label: int | None
    cx: float
    is_wheelchair: bool


@dataclass(frozen=True)
class SeatBlock:
    seats: tuple[SeatInfo, ...]
    center_distance: float

    @property
    def labels(self) -> list[str]:
        return [s.label for s in self.seats]

    @property
    def display_range(self) -> str:
        nums = [s.numeric_label for s in self.seats]
        if all(n is not None for n in nums):
            ordered = sorted(n for n in nums if n is not None)
            if ordered == list(range(ordered[0], ordered[-1] + 1)):
                return f"{ordered[0]}–{ordered[-1]}"
            return ", ".join(str(n) for n in ordered)
        return ", ".join(self.labels)

    @property
    def signature(self) -> str:
        return ",".join(s.key for s in self.seats)


@dataclass(frozen=True)
class ShowtimeMatch:
    presentation_id: str
    date: str
    start_time: str
    auditorium: str
    language_label: str
    price_czk: int | None
    booking_url: str
    best_block: SeatBlock
    all_blocks_count: int
    total_free_in_row: int


def parse_hhmm(value: str) -> dt_time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Neplatný čas: {value!r} (očekáván formát HH:MM)")
    return dt_time(int(parts[0]), int(parts[1]))


def is_time_in_window(event_dt_iso: str, time_from: str, time_to: str) -> bool:
    event_dt = datetime.fromisoformat(event_dt_iso)
    t = event_dt.time().replace(second=0, microsecond=0)
    return parse_hhmm(time_from) <= t <= parse_hhmm(time_to)


def is_date_in_range(date_str: str, date_from: str | None, date_to: str | None) -> bool:
    if date_from and date_str < date_from:
        return False
    if date_to and date_str > date_to:
        return False
    return True


def is_imax_event(event: dict[str, Any]) -> bool:
    auditorium = str(event.get("auditorium") or "").upper()
    tiny = str(event.get("auditoriumTinyName") or "").upper()
    attrs = [str(a).lower() for a in (event.get("attributeIds") or [])]
    return (
        tiny == "IMAX"
        or "IMAX" in auditorium
        or any("imax" in a for a in attrs)
        or "70-mm" in attrs
    )


def format_language(event: dict[str, Any]) -> str:
    langs = event.get("languages") or {}
    original = [x.upper() for x in (langs.get("original") or [])]
    dubbed = [x.upper() for x in (langs.get("dubbed") or [])]
    subtitles = [x.upper() for x in (langs.get("subtitles") or [])]
    attrs = {str(a).lower() for a in (event.get("attributeIds") or [])}

    parts: list[str] = []
    if dubbed:
        parts.append(f"dabing {'/'.join(dubbed)}")
    elif original:
        parts.append("/".join(original))

    if subtitles:
        parts.append(f"titulky {'/'.join(subtitles)}")
    elif "dubbed" in attrs and not dubbed:
        parts.append("dabing")

    format_tags: list[str] = []
    if "70-mm" in attrs:
        format_tags.append("70mm")
    if "3d" in attrs:
        format_tags.append("3D")
    elif "2d" in attrs:
        format_tags.append("2D")

    lang_text = ", ".join(parts) if parts else "neuveden"
    if format_tags:
        return f"{' '.join(format_tags)} | {lang_text}"
    return lang_text


def format_czech_date(date_str: str) -> str:
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    weekday = CZECH_WEEKDAYS[dt.weekday()]
    return f"{weekday} {dt.day}. {dt.month}. {dt.year}"


def extract_row_seats(seatplan: dict[str, Any], target_row: int) -> list[SeatInfo]:
    target_str = str(target_row)
    result: list[SeatInfo] = []
    sections = seatplan.get("S") or {}

    for area_id, area in sections.items():
        groups = area.get("G") or {}
        for group in groups.values():
            rows = group.get("R") or {}
            for row_key, row in rows.items():
                row_label = str(row.get("n") or row_key)
                if row_label != target_str:
                    continue
                for col_key_str, seat in (row.get("S") or {}).items():
                    label = str(seat.get("n") or "")
                    numeric_label = int(label) if label.isdigit() else None
                    rd = seat.get("rd") or {}
                    cx = float(rd.get("cx", 0))
                    is_wc = bool(seat.get("hc") == 1)
                    col_key = int(col_key_str)
                    key = f"{area_id}_{col_key_str}_{row_key}"
                    result.append(
                        SeatInfo(
                            key=key,
                            area_id=str(area_id),
                            row_key=str(row_key),
                            row_label=row_label,
                            col_key=col_key,
                            label=label,
                            numeric_label=numeric_label,
                            cx=cx,
                            is_wheelchair=is_wc,
                        )
                    )

    result.sort(key=lambda s: (s.area_id, s.cx, s.col_key))
    return result


def compute_normal_seat_step(row_seats: list[SeatInfo]) -> float:
    steps = [
        abs(b.cx - a.cx)
        for a, b in zip(row_seats, row_seats[1:])
        if a.area_id == b.area_id and abs(b.cx - a.cx) > 0
    ]
    if not steps:
        return 60.0
    steps.sort()
    return steps[len(steps) // 2]


def find_contiguous_blocks(
    row_seats: list[SeatInfo],
    free_keys: set[str],
    seat_count: int,
    center_seat: float,
    *,
    exclude_wheelchair: bool = True,
    max_center_distance: float | None = None,
) -> list[SeatBlock]:
    if seat_count <= 0 or not row_seats:
        return []

    normal_step = compute_normal_seat_step(row_seats)
    max_gap = normal_step * 1.4

    eligible = [
        s for s in row_seats if not (exclude_wheelchair and s.is_wheelchair)
    ]
    if len(eligible) < seat_count:
        return []

    blocks: list[SeatBlock] = []
    for i in range(len(eligible) - seat_count + 1):
        window = eligible[i : i + seat_count]
        if any(s.key not in free_keys for s in window):
            continue

        contiguous = True
        for a, b in zip(window, window[1:]):
            if a.area_id != b.area_id or a.row_key != b.row_key:
                contiguous = False
                break
            if abs(b.col_key - a.col_key) != 1:
                contiguous = False
                break
            if a.cx > 0 and b.cx > 0 and abs(b.cx - a.cx) > max_gap:
                contiguous = False
                break
        if not contiguous:
            continue

        nums = [s.numeric_label for s in window if s.numeric_label is not None]
        if len(nums) == seat_count:
            block_center = sum(nums) / seat_count
            distance = abs(block_center - center_seat)
        else:
            all_cx = [s.cx for s in eligible]
            mid_cx = (min(all_cx) + max(all_cx)) / 2 if all_cx else 0.0
            block_center_cx = sum(s.cx for s in window) / seat_count
            distance = abs(block_center_cx - mid_cx) / max(normal_step, 1.0)

        if max_center_distance is not None and distance > max_center_distance:
            continue

        blocks.append(SeatBlock(seats=tuple(window), center_distance=round(distance, 2)))

    blocks.sort(
        key=lambda b: (
            b.center_distance,
            0 if any(s.numeric_label == int(center_seat) for s in b.seats) else 1,
            b.display_range,
        )
    )
    return blocks


def format_distance_note(distance: float) -> str:
    if distance <= 0.5:
        return "přímo uprostřed"
    rounded = int(distance) if distance.is_integer() else round(distance, 1)
    return f"posun cca {rounded} míst od středu"


def format_telegram_message(match: ShowtimeMatch, movie_title: str, seat_count: int) -> str:
    date_label = format_czech_date(match.date)
    dist_note = format_distance_note(match.best_block.center_distance)
    price_line = ""
    if match.price_czk is not None:
        total = match.price_czk * seat_count
        price_line = f"\n<b>Cena:</b> {seat_count} × {match.price_czk} Kč = <b>{total:,} Kč</b>".replace(
            ",", " "
        )

    lines = [
        f"🎬 <b>{html.escape(movie_title)} — IMAX (Flora)</b>",
        f"<b>Termín:</b> {html.escape(date_label)} v <b>{html.escape(match.start_time)}</b>",
        f"<b>Formát:</b> {html.escape(match.language_label)}",
        f"<b>Řada {match.best_block.seats[0].row_label}:</b> sedadla <b>{html.escape(match.best_block.display_range)}</b> ({html.escape(dist_note)})",
        f"<b>Alternativ v řadě {match.best_block.seats[0].row_label}:</b> {match.all_blocks_count} bloků po {seat_count} místech (celkem {match.total_free_in_row} volných)",
    ]
    text = "\n".join(lines) + price_line
    text += f'\n\n👉 <a href="{html.escape(match.booking_url, quote=True)}">Otevřít výběr sedadel a koupit (host)</a>'
    return text


def should_notify(
    state: dict[str, Any],
    match: ShowtimeMatch,
) -> tuple[bool, str]:
    alerted = state.setdefault("alerted", {})
    prev = alerted.get(match.presentation_id)
    if prev is None:
        return True, "new_showtime"
    if match.best_block.center_distance < float(prev.get("center_distance", 9999)):
        return True, "better_center"
    if prev.get("signature") != match.best_block.signature and not prev.get("still_available", True):
        return True, "reappeared"
    return False, "already_alerted"


def prune_old_state(state: dict[str, Any], today_str: str) -> None:
    alerted = state.get("alerted")
    if not isinstance(alerted, dict):
        state["alerted"] = {}
        return
    to_delete = [
        pid for pid, info in alerted.items() if str(info.get("date") or "9999-99-99") < today_str
    ]
    for pid in to_delete:
        del alerted[pid]


class CinemaCityClient:
    def __init__(self, timeout: int = 20) -> None:
        self.timeout = timeout
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookie_jar)
        )
        self._uuid: str | None = None
        self._seatplan_cache: dict[tuple[int, int], dict[str, Any]] = {}

    def _base_headers(self, referer: str | None = None) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
        }
        if referer:
            headers["Referer"] = referer
        if self._uuid:
            headers["uuid"] = self._uuid
        return headers

    def _open_json(
        self,
        url: str,
        *,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        referer: str | None = None,
    ) -> Any:
        headers = self._base_headers(referer=referer)
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            if url.startswith("https://tickets.cinemacity.cz"):
                headers["Origin"] = "https://tickets.cinemacity.cz"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with self.opener.open(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def fetch_available_dates(self, cinema_id: str) -> list[str]:
        until_year = datetime.now().year + 1
        until_date = f"{until_year}-12-31"
        url = DATES_URL_TEMPLATE.format(cinema_id=cinema_id, until_date=until_date)
        data = self._open_json(url, referer="https://www.cinemacity.cz/cinemas/flora")
        return list((data.get("body") or {}).get("dates") or [])

    def fetch_film_events(self, cinema_id: str, date_str: str) -> list[dict[str, Any]]:
        url = EVENTS_URL_TEMPLATE.format(cinema_id=cinema_id, date=date_str)
        data = self._open_json(url, referer="https://www.cinemacity.cz/cinemas/flora")
        return list((data.get("body") or {}).get("events") or [])

    def init_ticket_session(self, presentation_id: str) -> None:
        order_url = ORDER_URL_TEMPLATE.format(presentation_id=presentation_id)
        req = urllib.request.Request(
            order_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
            },
        )
        with self.opener.open(req, timeout=self.timeout) as resp:
            resp.read()
        for cookie in self.cookie_jar:
            if cookie.name == "uuid" and cookie.domain.endswith("cinemacity.cz"):
                self._uuid = cookie.value
                break

    def fetch_presentation(self, presentation_id: str) -> dict[str, Any]:
        order_url = ORDER_URL_TEMPLATE.format(presentation_id=presentation_id)
        if not self._uuid:
            self.init_ticket_session(presentation_id)
        url = PRESENTATION_URL_TEMPLATE.format(presentation_id=presentation_id)
        return self._open_json(url, referer=order_url)

    def fetch_seatplan(self, venue_id: int, seatplan_id: int, presentation_id: str) -> dict[str, Any]:
        cache_key = (venue_id, seatplan_id)
        if cache_key in self._seatplan_cache:
            return self._seatplan_cache[cache_key]
        order_url = ORDER_URL_TEMPLATE.format(presentation_id=presentation_id)
        url = SEATPLAN_URL_TEMPLATE.format(venue_id=venue_id, seatplan_id=seatplan_id)
        data = self._open_json(url, method="POST", body={}, referer=order_url)
        self._seatplan_cache[cache_key] = data
        return data

    def fetch_free_seats(self, presentation_id: str, venue_type_id: int) -> set[str]:
        order_url = ORDER_URL_TEMPLATE.format(presentation_id=presentation_id)
        url = SEATS_STATUS_URL_TEMPLATE.format(
            presentation_id=presentation_id, venue_type_id=venue_type_id
        )
        try:
            data = self._open_json(url, referer=order_url)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                logging.info("Obnovuji session pro tickets.cinemacity.cz (HTTP %s)...", exc.code)
                self.init_ticket_session(presentation_id)
                self.fetch_presentation(presentation_id)
                data = self._open_json(url, referer=order_url)
            else:
                raise
        seats_map = data.get("seats") or {}
        return {k for k, v in seats_map.items() if v == 0}


def send_telegram_message(bot_token: str, chat_id: str, html_text: str, timeout: int = 15) -> None:
    if not bot_token or not chat_id:
        raise ValueError("Chybí telegram_bot_token nebo telegram_chat_id.")
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "false",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API vrátilo chybu: {result}")


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    # Allow environment variables to override tokens securely
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        cfg["telegram_bot_token"] = os.environ["TELEGRAM_BOT_TOKEN"]
    if os.environ.get("TELEGRAM_CHAT_ID"):
        cfg["telegram_chat_id"] = os.environ["TELEGRAM_CHAT_ID"]
    return cfg


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"alerted": {}}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError) as exc:
        logging.warning("Nepodařilo se načíst state.json (%s), začínám s prázdným stavem.", exc)
    return {"alerted": {}}


def save_state(path: Path, state: dict[str, Any]) -> None:
    tmp_path = path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    tmp_path.replace(path)


def extract_regular_price(presentation: dict[str, Any]) -> int | None:
    levels = presentation.get("priceLevels") or []
    for lvl in levels:
        if str(lvl.get("name") or "").lower() == "regular" and lvl.get("minPrice") is not None:
            return int(lvl["minPrice"])
    if levels and levels[0].get("minPrice") is not None:
        return int(levels[0]["minPrice"])
    return None


def scan_once(
    cfg: dict[str, Any],
    client: CinemaCityClient,
    state: dict[str, Any],
    *,
    dry_run: bool = False,
    date_from_override: str | None = None,
    date_to_override: str | None = None,
    seat_count_override: int | None = None,
) -> list[ShowtimeMatch]:
    cinema_id = str(cfg["cinema_id"])
    movie_id = str(cfg["movie_id"]).lower()
    require_imax = bool(cfg.get("require_imax", True))
    date_from = date_from_override if date_from_override is not None else cfg.get("date_from")
    date_to = date_to_override if date_to_override is not None else cfg.get("date_to")
    time_from = str(cfg.get("time_from", "16:00"))
    time_to = str(cfg.get("time_to", "20:00"))
    target_row = int(cfg.get("target_row", 8))
    center_seat = float(cfg.get("center_seat", 19.5))
    seat_count = int(seat_count_override if seat_count_override is not None else cfg.get("seat_count", 6))
    max_center_distance = cfg.get("max_center_distance")
    if max_center_distance is not None:
        max_center_distance = float(max_center_distance)
    exclude_wheelchair = bool(cfg.get("exclude_wheelchair", True))

    today_str = datetime.now().strftime("%Y-%m-%d")
    prune_old_state(state, today_str)

    all_dates = client.fetch_available_dates(cinema_id)
    target_dates = [
        d for d in all_dates if d >= today_str and is_date_in_range(d, date_from, date_to)
    ]

    logging.info(
        "Dostupných dní od %s: %d (v kině celkem %d termínů).",
        date_from or today_str,
        len(target_dates),
        len(all_dates),
    )

    candidate_events: list[dict[str, Any]] = []
    for date_str in target_dates:
        events = client.fetch_film_events(cinema_id, date_str)
        for ev in events:
            if str(ev.get("filmId") or "").lower() != movie_id:
                continue
            if require_imax and not is_imax_event(ev):
                continue
            ev_dt = str(ev.get("eventDateTime") or "")
            if not ev_dt or not is_time_in_window(ev_dt, time_from, time_to):
                continue
            candidate_events.append(ev)

    if not candidate_events:
        logging.info(
            "Zatím žádná projekce filmu %s (IMAX=%s) mezi %s–%s pro zadané dny.",
            cfg.get("movie_title", movie_id),
            require_imax,
            time_from,
            time_to,
        )
        return []

    logging.info("Nalezeno %d odpovídajících projekcí ke kontrole sedadel.", len(candidate_events))
    matches: list[ShowtimeMatch] = []
    seen_available_pids: set[str] = set()
    checked_pids: set[str] = set()
    bot_token = str(cfg.get("telegram_bot_token") or "")
    chat_id = str(cfg.get("telegram_chat_id") or "")
    now_dt = datetime.now()

    for ev in candidate_events:
        pid = str(ev.get("presentationCode") or ev.get("id"))
        ev_dt = str(ev["eventDateTime"])
        date_str = ev_dt[:10]
        start_time = ev_dt[11:16]

        if datetime.fromisoformat(ev_dt) <= now_dt:
            logging.info("  %s %s (%s): projekce již začala/proběhla.", date_str, start_time, pid)
            continue

        if ev.get("soldOut"):
            checked_pids.add(pid)
            logging.info("  %s %s (%s): vyprodáno (soldOut).", date_str, start_time, pid)
            continue

        composite = ev.get("compositeBookingLink") or {}
        if composite.get("blockOnlineSales"):
            checked_pids.add(pid)
            logging.info("  %s %s (%s): online prodej zablokován.", date_str, start_time, pid)
            continue

        try:
            pres_payload = client.fetch_presentation(pid)
        except Exception as exc:
            logging.warning("  %s %s (%s): chyba při načtení detailu (%s).", date_str, start_time, pid, exc)
            continue

        if pres_payload.get("error"):
            checked_pids.add(pid)
            err = pres_payload["error"]
            logging.info(
                "  %s %s (%s): přeskočeno (%s: %s).",
                date_str,
                start_time,
                pid,
                err.get("error"),
                err.get("message"),
            )
            continue

        pres = pres_payload.get("presentation") or {}
        venue_id = int(pres.get("venueId", 80))
        seatplan_id = int(pres.get("seatplanId", 1))
        venue_type_id = int(pres.get("venueTypeId", 1))
        price_czk = extract_regular_price(pres)

        try:
            seatplan = client.fetch_seatplan(venue_id, seatplan_id, pid)
            free_keys = client.fetch_free_seats(pid, venue_type_id)
        except Exception as exc:
            logging.warning("  %s %s (%s): chyba při načtení sedadel (%s).", date_str, start_time, pid, exc)
            continue

        checked_pids.add(pid)

        row_seats = extract_row_seats(seatplan, target_row)
        total_free_in_row = sum(1 for s in row_seats if s.key in free_keys)
        blocks = find_contiguous_blocks(
            row_seats,
            free_keys,
            seat_count=seat_count,
            center_seat=center_seat,
            exclude_wheelchair=exclude_wheelchair,
            max_center_distance=max_center_distance,
        )

        if not blocks:
            logging.info(
                "  %s %s (%s): řada %d má %d volných sedadel, ale žádné %d vedle sebe.",
                date_str,
                start_time,
                pid,
                target_row,
                total_free_in_row,
                seat_count,
            )
            continue

        best = blocks[0]
        seen_available_pids.add(pid)
        match = ShowtimeMatch(
            presentation_id=pid,
            date=date_str,
            start_time=start_time,
            auditorium=str(ev.get("auditorium") or "IMAX"),
            language_label=format_language(ev),
            price_czk=price_czk,
            booking_url=ORDER_URL_TEMPLATE.format(presentation_id=pid),
            best_block=best,
            all_blocks_count=len(blocks),
            total_free_in_row=total_free_in_row,
        )
        matches.append(match)
        logging.info(
            "  ✅ %s %s (%s): NALEZENO! Řada %d sedadla %s (%s) — %s",
            date_str,
            start_time,
            pid,
            target_row,
            best.display_range,
            format_distance_note(best.center_distance),
            match.booking_url,
        )

        notify, reason = should_notify(state, match)
        if not notify:
            logging.info("     (už oznámeno dříve, neposílám znovu)")
            continue

        msg = format_telegram_message(match, str(cfg.get("movie_title", "Duna")), seat_count)
        if dry_run:
            logging.info("     [DRY-RUN] Důvod: %s — zpráva by šla na Telegram.", reason)
        elif bot_token and chat_id:
            try:
                send_telegram_message(bot_token, chat_id, msg)
                logging.info("     📨 Telegram notifikace odeslána (%s).", reason)
                state.setdefault("alerted", {})[pid] = {
                    "date": date_str,
                    "start_time": start_time,
                    "signature": best.signature,
                    "range": best.display_range,
                    "center_distance": best.center_distance,
                    "still_available": True,
                    "alerted_at": datetime.now().isoformat(timespec="seconds"),
                }
            except Exception as exc:
                logging.error("     ❌ Nepodařilo se odeslat Telegram zprávu: %s", exc)
        else:
            logging.warning(
                "     ⚠️ Telegram není nastaven (vyplň telegram_bot_token a telegram_chat_id v config.json)."
            )

    # Mark previously alerted showtimes as unavailable if a clean check lost their block
    for pid, info in (state.get("alerted") or {}).items():
        if pid in checked_pids and pid not in seen_available_pids and info.get("still_available", True):
            info["still_available"] = False

    return matches


def setup_logging(log_path: Path) -> None:
    handlers: list[logging.Handler] = [
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(log_path, encoding="utf-8"),
    ]
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Hlídač lístků Cinema City Praha Flora — Duna IMAX (Telegram notifikace)."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Cesta ke config.json")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH, help="Cesta ke state.json")
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG_PATH, help="Cesta k log souboru")
    parser.add_argument("--once", action="store_true", help="Provést jen jednu kontrolu a ukončit")
    parser.add_argument("--dry-run", action="store_true", help="Neposílat zprávy na Telegram ani neukládat stav")
    parser.add_argument("--test-telegram", action="store_true", help="Poslat testovací zprávu na Telegram a skončit")
    parser.add_argument("--date-from", type=str, default=None, help="Přepsat date_from (YYYY-MM-DD)")
    parser.add_argument("--date-to", type=str, default=None, help="Přepsat date_to (YYYY-MM-DD)")
    parser.add_argument("--seat-count", type=int, default=None, help="Přepsat počet míst vedle sebe")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(args.log)

    cfg = load_config(args.config)
    if args.test_telegram:
        bot_token = str(cfg.get("telegram_bot_token") or "")
        chat_id = str(cfg.get("telegram_chat_id") or "")
        test_msg = (
            "✅ <b>Test hlídače Cinema City Flora funguje!</b>\n"
            f"Film: <b>{html.escape(str(cfg.get('movie_title')))}</b> (IMAX)\n"
            f"Datum od: <code>{html.escape(str(cfg.get('date_from')))}</code>\n"
            f"Čas: <code>{html.escape(str(cfg.get('time_from')))}–{html.escape(str(cfg.get('time_to')))}</code>\n"
            f"Hledám: <b>{cfg.get('seat_count')} míst vedle sebe</b> v <b>{cfg.get('target_row')}. řadě</b> od středu."
        )
        send_telegram_message(bot_token, chat_id, test_msg)
        logging.info("Testovací Telegram zpráva odeslána.")
        return 0

    interval = max(60, int(cfg.get("poll_interval_seconds", 300)))
    client = CinemaCityClient()
    state = load_state(args.state)

    logging.info(
        "Spouštím hlídač: %s | %s | IMAX=%s | od %s | čas %s–%s | řada %s | %s míst | interval %ds",
        cfg.get("cinema_name"),
        cfg.get("movie_title"),
        cfg.get("require_imax", True),
        args.date_from or cfg.get("date_from"),
        cfg.get("time_from"),
        cfg.get("time_to"),
        cfg.get("target_row"),
        args.seat_count or cfg.get("seat_count"),
        interval,
    )

    while True:
        try:
            scan_once(
                cfg,
                client,
                state,
                dry_run=args.dry_run,
                date_from_override=args.date_from,
                date_to_override=args.date_to,
                seat_count_override=args.seat_count,
            )
            if not args.dry_run:
                save_state(args.state, state)
        except KeyboardInterrupt:
            logging.info("Ukončeno uživatelem.")
            return 0
        except Exception as exc:
            logging.error("Chyba během kontroly: %s", exc)
            if args.once:
                return 1

        if args.once:
            return 0

        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            logging.info("Ukončeno uživatelem.")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
