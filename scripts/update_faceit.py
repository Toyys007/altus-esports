import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

API_KEY = os.environ.get("FACEIT_API_KEY", "").strip()
BASE_URL = "https://open.faceit.com/data/v4"
STATS_PATH = Path("stats.json")

# 9 декабря 2026, 13:00:00 CET (UTC+1) == 9 декабря 2026, 12:00:00 UTC == 1765281600
MIN_TIMESTAMP_UNIX = 1765281600

ROSTER = [
    {"nick": "Toyys007", "fullName": "Евгений", "group": "starter", "statusLabel": "Starter", "role": "IGL / Rifler"},
    {"nick": "Comrad", "fullName": "Давид", "group": "starter", "statusLabel": "Starter", "role": "Support / Rifler"},
    {"nick": "mushamihail", "fullName": "Иван", "group": "starter", "statusLabel": "Starter", "role": "Entry / Rifler"},
    {"nick": "zxcsufferd", "fullName": "Константин", "group": "starter", "statusLabel": "Starter", "role": "Lurker / Rifler"},
    {"nick": "Ice_k0t", "altNick": "Admiral-UEB1", "fullName": "Александр", "group": "starter", "statusLabel": "Starter", "role": "Entry / Rifler"},
    {"nick": "D1MPLEY1", "fullName": "Дмитрий", "group": "rotation", "statusLabel": "Stand-in", "role": "AWPer / Rifler"},
    {"nick": "9_Shadow_9", "fullName": "Никита", "group": "rotation", "statusLabel": "Substitute", "role": "Support / Rifler"},
]


def faceit_get(path: str, allow_404: bool = False) -> dict | None:
    if not API_KEY:
        raise RuntimeError("Не задана переменная окружения FACEIT_API_KEY")
    req = Request(
        f"{BASE_URL}{path}",
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Accept": "application/json",
            "User-Agent": "ALTUS-ESPORTS-StrictSeason10/1.0",
        },
    )
    try:
        with urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        if allow_404 and exc.code == 404:
            return None
        raise RuntimeError(f"FACEIT API {exc.code} на {path}: {body}") from exc


def resolve_player(member: dict, cached_player: dict | None) -> tuple[str, str]:
    if cached_player and cached_player.get("playerId"):
        return str(cached_player["playerId"]), str(cached_player.get("faceitNick") or member["nick"])

    candidates = [member["nick"]]
    if member.get("altNick"):
        candidates.append(member["altNick"])

    for candidate in candidates:
        data = faceit_get(f"/players?nickname={quote(candidate)}", allow_404=True)
        if data and data.get("player_id"):
            return str(data["player_id"]), str(data.get("nickname") or candidate)

    raise RuntimeError(f"Не найден игрок на FACEIT: {candidates}")


def normalize_ts(val) -> int:
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, (int, float)):
        ts = int(val)
        return ts // 1000 if ts > 10_000_000_000 else (ts if ts > 0 else 0)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return 0
        if s.isdigit():
            ts = int(s)
            return ts // 1000 if ts > 10_000_000_000 else (ts if ts > 0 else 0)
        try:
            return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return 0
    return 0


def extract_match_timestamp(payload: dict) -> int:
    for key in ("finished_at", "started_at", "game_start_at", "configured_at"):
        ts = normalize_ts(payload.get(key))
        if ts > 0:
            return ts
    return 0


def is_after_season_start(ts: int, min_ts: int) -> bool:
    # Строго с 2026-12-09 13:00 CET (1765281600) и не позже текущего момента (+5 мин на рассинхрон часов)
    max_ts = int(time.time()) + 300
    return ts >= min_ts and ts <= max_ts


def extract_match_player_stats(stats_payload: dict, player_id: str) -> dict | None:
    for round_item in stats_payload.get("rounds", []):
        for team in round_item.get("teams", []):
            for player in team.get("players", []):
                if player.get("player_id") == player_id:
                    ps = player.get("player_stats", {})
                    kills = int(float(ps.get("Kills", 0) or 0))
                    deaths = int(float(ps.get("Deaths", 0) or 0))
                    assists = int(float(ps.get("Assists", 0) or 0))

                    adr_raw = ps.get("ADR")
                    if adr_raw in (None, ""):
                        adr_raw = ps.get("Average Damage per Round")
                    adr = float(adr_raw) if adr_raw not in (None, "") else None

                    result_raw = str(ps.get("Result", "")).strip()
                    win = 1 if result_raw == "1" else 0
                    loss = 1 if result_raw == "0" else 0

                    return {
                        "kills": kills,
                        "deaths": deaths,
                        "assists": assists,
                        "adr": adr,
                        "win": win,
                        "loss": loss,
                    }
    return None


def main() -> None:
    # Всегда опираемся на 1765281600, а если задан SEASON_10_START_UNIX — берём максимум из двух, чтобы случайно не понизить порог
    env_raw = os.environ.get("SEASON_10_START_UNIX", "").strip()
    env_ts = normalize_ts(env_raw) if env_raw else 0
    season_start = max(MIN_TIMESTAMP_UNIX, env_ts)

    start_dt = datetime.fromtimestamp(season_start, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"Жёсткий фильтр: матчи строго с {start_dt} (unix={season_start}, 2026-12-09 13:00 CET)")

    existing = {}
    if STATS_PATH.exists():
        try:
            existing = json.loads(STATS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = {}

    existing_by_nick = {
        item.get("nick"): item
        for item in existing.get("players", [])
        if isinstance(item, dict) and item.get("nick")
    }

    match_details_cache: dict[str, dict | None] = {}
    match_stats_cache: dict[str, dict | None] = {}
    players_out = []

    for member in ROSTER:
        nick = member["nick"]
        prev = existing_by_nick.get(nick)
        player_id, resolved_nick = resolve_player(member, prev)

        history = faceit_get(f"/players/{player_id}/history?game=cs2&limit=100") or {}
        raw_items = history.get("items", [])

        filtered_matches = []
        seen_ids = set()

        for item in raw_items:
            mid = str(item.get("match_id", "")).strip()
            if not mid or mid in seen_ids:
                continue

            ts = extract_match_timestamp(item)
            if ts == 0:
                if mid not in match_details_cache:
                    match_details_cache[mid] = faceit_get(f"/matches/{mid}", allow_404=True)
                    time.sleep(0.1)
                if match_details_cache[mid]:
                    ts = extract_match_timestamp(match_details_cache[mid])

            if not is_after_season_start(ts, season_start):
                continue

            seen_ids.add(mid)
            filtered_matches.append((ts, mid))

        filtered_matches.sort(key=lambda x: x[0])

        wins = losses = kills = deaths = assists = 0
        adr_values = []
        counted_match_ids = []

        for ts, match_id in filtered_matches:
            if not is_after_season_start(ts, season_start):
                continue

            if match_id not in match_stats_cache:
                match_stats_cache[match_id] = faceit_get(f"/matches/{match_id}/stats", allow_404=True)
                time.sleep(0.15)

            stats_payload = match_stats_cache[match_id]
            if not stats_payload:
                continue

            parsed = extract_match_player_stats(stats_payload, player_id)
            if not parsed:
                continue

            dt_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            print(f"  [{nick}] +{match_id} ({dt_str}, ts={ts})")

            counted_match_ids.append(match_id)
            wins += parsed["win"]
            losses += parsed["loss"]
            kills += parsed["kills"]
            deaths += parsed["deaths"]
            assists += parsed["assists"]
            if parsed["adr"] is not None:
                adr_values.append(parsed["adr"])

        games = len(counted_match_ids)
        kd = round(kills / deaths, 2) if deaths > 0 else float(kills)
        avg_adr = round(sum(adr_values) / len(adr_values), 1) if adr_values else 0.0
        est_rating = (
            round(max(0.1, (kd * 0.65) + ((avg_adr / 100.0) * 0.45)), 2)
            if games > 0
            else 0.0
        )

        print(f"{nick}: засчитано матчей с 2026-12-09 13:00 CET -> {games} ({wins}–{losses})")

        entry = {
            "nick": nick,
            "faceitNick": resolved_nick,
            "faceitUrl": f"https://www.faceit.com/ru/players/{quote(resolved_nick)}",
            "fullName": member["fullName"],
            "group": member["group"],
            "statusLabel": member["statusLabel"],
            "role": member["role"],
            "playerId": player_id,
            "games": games,
            "record": f"{wins}–{losses}",
            "rating": est_rating,
            "kills": kills,
            "deaths": deaths,
            "assists": assists,
            "kd": kd,
            "adr": avg_adr,
            "season10MatchIds": counted_match_ids,
        }
        if member.get("altNick"):
            entry["altNick"] = member["altNick"]

        players_out.append(entry)

    output = {
        "season": 10,
        "seasonStartLabel": "2026-12-09 13:00 CET",
        "season10StartUnix": season_start,
        "updatedAtUnix": int(time.time()),
        "players": players_out,
    }
    STATS_PATH.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Готово. Записано в {STATS_PATH} (порог unix={season_start}).")


if __name__ == "__main__":
    main()