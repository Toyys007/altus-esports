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

DEFAULT_SEASON_10_START = int(datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc).timestamp())

ROSTER = [
    {
        "nick": "Toyys007",
        "fullName": "Евгений",
        "group": "starter",
        "statusLabel": "Starter",
        "role": "IGL / Rifler",
    },
    {
        "nick": "Comrad",
        "fullName": "Давид",
        "group": "starter",
        "statusLabel": "Starter",
        "role": "Support / Rifler",
    },
    {
        "nick": "mushamihail",
        "fullName": "Иван",
        "group": "starter",
        "statusLabel": "Starter",
        "role": "Entry / Rifler",
    },
    {
        "nick": "zxcsufferd",
        "fullName": "Константин",
        "group": "starter",
        "statusLabel": "Starter",
        "role": "Lurker / Rifler",
    },
    {
        "nick": "Ice_k0t",
        "altNick": "Admiral-UEB1",
        "fullName": "Александр",
        "group": "starter",
        "statusLabel": "Starter",
        "role": "Entry / Rifler",
    },
    {
        "nick": "D1MPLEY1",
        "fullName": "Дмитрий",
        "group": "rotation",
        "statusLabel": "Stand-in",
        "role": "AWPer / Rifler",
    },
    {
        "nick": "9_Shadow_9",
        "fullName": "Никита",
        "group": "rotation",
        "statusLabel": "Substitute",
        "role": "Support / Rifler",
    },
]


def get_season_start() -> int:
    raw = os.environ.get("SEASON_10_START_UNIX", "").strip()
    if raw:
        return int(raw)
    return DEFAULT_SEASON_10_START


def faceit_get(path: str, allow_404: bool = False) -> dict | None:
    if not API_KEY:
        raise RuntimeError("Не задана переменная окружения FACEIT_API_KEY")
    req = Request(
        f"{BASE_URL}{path}",
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Accept": "application/json",
            "User-Agent": "ALTUS-ESPORTS-Season10-Updater/1.0",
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


def resolve_player_id(member: dict, cached_player: dict | None) -> str:
    if cached_player and cached_player.get("playerId"):
        return str(cached_player["playerId"])

    candidates = [member["nick"]]
    if member.get("altNick"):
        candidates.append(member["altNick"])

    for candidate in candidates:
        encoded = quote(candidate)
        data = faceit_get(f"/players?nickname={encoded}", allow_404=True)
        if data and data.get("player_id"):
            return str(data["player_id"])

    raise RuntimeError(f"Не найден игрок на FACEIT: {candidates}")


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
    season_start = get_season_start()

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

    match_stats_cache: dict[str, dict | None] = {}
    players_out = []

    for member in ROSTER:
        nick = member["nick"]
        prev = existing_by_nick.get(nick)
        player_id = resolve_player_id(member, prev)

        history = faceit_get(
            f"/players/{player_id}/history?game=cs2&from={season_start}&limit=100"
        ) or {}
        raw_items = history.get("items", [])

        season_matches = []
        for item in raw_items:
            ts = int(item.get("finished_at") or item.get("started_at") or 0)
            if ts >= season_start and item.get("match_id"):
                season_matches.append((ts, str(item["match_id"])))

        seen_ids = set()
        ordered_matches = []
        for ts, mid in sorted(season_matches, key=lambda x: x[0]):
            if mid not in seen_ids:
                seen_ids.add(mid)
                ordered_matches.append((ts, mid))

        wins = 0
        losses = 0
        kills = 0
        deaths = 0
        assists = 0
        adr_values = []
        counted_match_ids = []

        for _, match_id in ordered_matches:
            if match_id not in match_stats_cache:
                stats_payload = faceit_get(f"/matches/{match_id}/stats", allow_404=True)
                if stats_payload is None:
                    print(f"[WARN] Нет статистики (404) для матча {match_id}, пропускаем")
                match_stats_cache[match_id] = stats_payload
                time.sleep(0.15)

            stats_payload = match_stats_cache[match_id]
            if not stats_payload:
                continue

            parsed = extract_match_player_stats(stats_payload, player_id)
            if not parsed:
                continue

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

        entry = {
            "nick": nick,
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

    has_any_api_games = any(p["games"] > 0 for p in players_out)
    final_players = (
        players_out
        if has_any_api_games or not existing.get("players")
        else existing["players"]
    )

    output = {
        "season": 10,
        "season10StartUnix": season_start,
        "updatedAtUnix": int(time.time()),
        "players": final_players,
    }
    STATS_PATH.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Готово. Сезон: 10, старт (UTC): {season_start}, игроков: {len(final_players)}")


if __name__ == "__main__":
    main()