import logging
import uuid
import os
import time
from collections import defaultdict
from datetime import datetime
from math import ceil, sqrt
from statistics import mean, pstdev
from zoneinfo import ZoneInfo
import random

import requests
from dotenv import load_dotenv
from flask import Flask, render_template, request

import boto3
from boto3.dynamodb.conditions import Key
from decimal import Decimal

load_dotenv()

AWS_REGION = os.getenv("AWS_REGION", "us-east-1")

dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)

games_table = dynamodb.Table("nba-edge-games")
lineups_table = dynamodb.Table("nba-edge-lineups")
injuries_table = dynamodb.Table("nba-edge-injuries")
reference_table = dynamodb.Table("nba-edge-reference")
player_stats_table = dynamodb.Table("nba-edge-player-stats")
shot_charts_table = dynamodb.Table("nba-edge-shot-charts")

PLAYER_STATS_URL = "https://api.balldontlie.io/v1/stats"
GAMES_URL = "https://api.balldontlie.io/v1/games"
SEASON_AVERAGES_URL = "https://api.balldontlie.io/v1/season_averages/general"
SHOT_CHARTS_URL = "https://api.balldontlie.io/nba/v1/shot_charts"

SEASONS = (2025, 2026)
CACHE_SECONDS = int(os.getenv("LINEUP_CACHE_SECONDS", "1800"))

MIN_SIMILAR_LINEUP_MINUTES = 5
SIMILAR_LINEUP_PERCENTAGE = 0.10
LOCAL_TZ = ZoneInfo("America/New_York")

app = Flask(__name__)

# ---------------------------------------------------------
# CloudWatch application logging
# ---------------------------------------------------------

class CloudWatchLogHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.client = boto3.client("logs", region_name=AWS_REGION)
        self.log_group = "/nba-edge/application"
        self.log_stream = (
            f"app-{datetime.now(LOCAL_TZ).strftime('%Y%m%d-%H%M%S')}"
            f"-{uuid.uuid4().hex[:8]}"
        )
        self.client.create_log_stream(
            logGroupName=self.log_group,
            logStreamName=self.log_stream,
        )

    def emit(self, record):
        try:
            self.client.put_log_events(
                logGroupName=self.log_group,
                logStreamName=self.log_stream,
                logEvents=[{
                    "timestamp": int(record.created * 1000),
                    "message": self.format(record),
                }],
            )
        except Exception:
            self.handleError(record)


try:
    cloudwatch_handler = CloudWatchLogHandler()
    cloudwatch_handler.setLevel(logging.INFO)
    cloudwatch_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s - %(message)s")
    )
    app.logger.addHandler(cloudwatch_handler)
    app.logger.setLevel(logging.INFO)
    app.logger.info("NBA-EDGE application started")
except Exception as exc:
    print(f"CloudWatch logging unavailable: {exc}")


session = requests.Session()


@app.after_request
def log_dashboard_request(response):
    app.logger.info(
        "HTTP %s %s -> %s",
        request.method,
        request.path,
        response.status_code,
    )
    return response


_stats_cache = {"created": 0, "seasons": None, "data": None}
_season_game_cache = {
    "created": 0,
    "season": None,
    "ids": set(),
}
_reference_cache = {"created": 0, "players": {}, "teams": {}}


def get_headers():
    api_key = os.getenv("BALLDONTLIE_API_KEY")
    if not api_key:
        raise RuntimeError("Missing BALLDONTLIE_API_KEY in your .env file.")
    return {"Authorization": api_key}


def api_get(url, params=None):
    response = session.get(
        url, headers=get_headers(), params=params or {}, timeout=30
    )
    response.raise_for_status()
    return response.json()


def get_all_pages(url, params):
    all_rows = []
    page_params = dict(params)
    while True:
        payload = api_get(url, page_params)
        all_rows.extend(payload.get("data", []))
        next_cursor = payload.get("meta", {}).get("next_cursor")
        if next_cursor is None:
            break
        page_params["cursor"] = next_cursor
    return all_rows

def get_game_ids_for_season(season):
    """Retrieve all game IDs belonging to a specific NBA season."""
    now = time.time()

    if (
        _season_game_cache["season"] == season
        and now - _season_game_cache["created"] < CACHE_SECONDS
    ):
        return _season_game_cache["ids"]

    games = get_all_pages(
        GAMES_URL,
        {
            "seasons[]": [season],
            "per_page": 100,
        }
    )

    game_ids = {
        int(game["id"])
        for game in games
        if game.get("id") is not None
        and int(game.get("season", season)) == season
    }

    _season_game_cache.update(
        created=now,
        season=season,
        ids=game_ids,
    )

    print(f"Retrieved {len(game_ids)} game IDs for NBA season {season}.")
    return game_ids


def convert_dynamodb_numbers(value):
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        return {key: convert_dynamodb_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [convert_dynamodb_numbers(item) for item in value]
    return value


def get_games(game_date):
    """Retrieve one day's games and attached lineups from DynamoDB."""
    print(f"\nFetching games from DynamoDB for {game_date}...")
    pk = f"DATE#{game_date}"
    response = games_table.query(KeyConditionExpression=Key("pk").eq(pk))
    items = response.get("Items", [])

    while response.get("LastEvaluatedKey"):
        response = games_table.query(
            KeyConditionExpression=Key("pk").eq(pk),
            ExclusiveStartKey=response["LastEvaluatedKey"],
        )
        items.extend(response.get("Items", []))

    games = []
    for raw_item in items:
        item = convert_dynamodb_numbers(raw_item)
        home_team = item.get("home_team") or {}
        visitor_team = item.get("visitor_team") or {}

        home_team_name = (
            home_team.get("full_name") or home_team.get("name", "")
            if isinstance(home_team, dict) else home_team
        )
        away_team_name = (
            visitor_team.get("full_name") or visitor_team.get("name", "")
            if isinstance(visitor_team, dict) else visitor_team
        )

        home_team_id = item.get("home_team_id")
        if home_team_id is None and isinstance(home_team, dict):
            home_team_id = home_team.get("id")

        away_team_id = item.get("visitor_team_id", item.get("away_team_id"))
        if away_team_id is None and isinstance(visitor_team, dict):
            away_team_id = visitor_team.get("id")

        games.append({
            "game_id": item.get("game_id"),
            "date": item.get("date", game_date),
            "status": item.get("status", ""),
            "home_team": home_team_name,
            "away_team": away_team_name,
            "home_team_id": home_team_id,
            "away_team_id": away_team_id,
            "actual_lineups": item.get("actual_lineups") or [],
            "projected_lineups": item.get("projected_lineups") or [],
        })

    print(f"Retrieved {len(games)} games from DynamoDB.")
    return games


def get_team_injuries(game_date, team_ids):
    """Retrieve injury records for each team from the selected game date."""
    injuries_by_team = defaultdict(list)

    for team_id in team_ids:
        pk = f"DATE#{game_date}#TEAM#{team_id}"
        response = injuries_table.query(KeyConditionExpression=Key("pk").eq(pk))
        items = response.get("Items", [])

        while response.get("LastEvaluatedKey"):
            response = injuries_table.query(
                KeyConditionExpression=Key("pk").eq(pk),
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            items.extend(response.get("Items", []))

        for raw_item in items:
            item = convert_dynamodb_numbers(raw_item)
            print("DEBUG INJURY:", {
                "player_id": item.get("player_id"),
                "player": item.get("player"),
                "description": item.get("description"),
            })
            injuries_by_team[str(team_id)].append({
                "player_id": item.get("player_id"),
                "player": item.get("player") or {},
                "status": item.get("status", ""),
                "description": item.get("description", ""),
                "return_date": item.get("return_date"),
            })

    return injuries_by_team


def normalize_team_lineups(actual_rows, projected_rows):
    """Prefer actual starters; fill a missing team with its projected five."""
    result = {}

    for row in actual_rows:
        team = row.get("team") or {}
        player = row.get("player") or {}
        team_id = team.get("id")
        if not team_id or not player.get("id") or not row.get("starter"):
            continue
        entry = result.setdefault(team_id, {
            "source": "Actual lineup",
            "status": "Confirmed starters",
            "players": [],
        })
        entry["players"].append({
            "player_id": player["id"],
            "name": f'{player.get("first_name", "")} {player.get("last_name", "")}'.strip(),
            "position": row.get("position") or player.get("position") or "—",
            "starter": True,
        })

    for row in projected_rows:
        team_id = row.get("team_id") or (row.get("team") or {}).get("id")
        if not team_id or len(result.get(team_id, {}).get("players", [])) >= 5:
            continue
        projected_players = []
        for item in row.get("lineup", []):
            player = item.get("player") or {}
            if not player.get("id"):
                continue
            projected_players.append({
                "player_id": player["id"],
                "name": f'{player.get("first_name", "")} {player.get("last_name", "")}'.strip(),
                "position": item.get("position") or "—",
                "starter": True,
            })
        if projected_players:
            result[team_id] = {
                "source": "Projected lineup",
                "status": row.get("status", "Projection"),
                "players": projected_players[:5],
            }

    return result


def get_season_lineup_stats(seasons):
    """Load historical lineup records from the combined 2025-2026 partition."""
    now = time.time()
    seasons = tuple(seasons)

    if (_stats_cache["data"] is not None
            and _stats_cache["seasons"] == seasons
            and now - _stats_cache["created"] < CACHE_SECONDS):
        return _stats_cache["data"]

    # This partition intentionally contains the 2025 and 2026 season data.
    partition = "SEASON#2025-2026"
    response = lineups_table.query(KeyConditionExpression=Key("pk").eq(partition))
    rows = response.get("Items", [])

    while response.get("LastEvaluatedKey"):
        response = lineups_table.query(
            KeyConditionExpression=Key("pk").eq(partition),
            ExclusiveStartKey=response["LastEvaluatedKey"],
        )
        rows.extend(response.get("Items", []))

    rows = [convert_dynamodb_numbers(row) for row in rows]
    _stats_cache.update(created=now, seasons=seasons, data=rows)
    print(f"Retrieved {len(rows)} historical lineup records from DynamoDB.")
    return rows


def get_reference_data(player_ids):
    """Bulk-load player and team display names from the DynamoDB reference table."""
    now = time.time()
    if now - _reference_cache["created"] >= CACHE_SECONDS:
        _reference_cache.update(created=now, players={}, teams={})

    def query_reference_partition(partition):
        response = reference_table.query(
            KeyConditionExpression=Key("pk").eq(partition)
        )
        records = response.get("Items", [])
        while response.get("LastEvaluatedKey"):
            response = reference_table.query(
                KeyConditionExpression=Key("pk").eq(partition),
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            records.extend(response.get("Items", []))
        return [convert_dynamodb_numbers(record) for record in records]

    if not _reference_cache["players"] and player_ids:
        for player in query_reference_partition("PLAYER"):
            player_id = player.get("id")
            if player_id is not None:
                _reference_cache["players"][int(player_id)] = (
                    f'{player.get("first_name", "")} {player.get("last_name", "")}'.strip()
                )

    if not _reference_cache["teams"]:
        for team in query_reference_partition("TEAM"):
            team_id = team.get("id")
            if team_id is not None:
                _reference_cache["teams"][int(team_id)] = (
                    team.get("full_name") or team.get("name") or f"Team {team_id}"
                )

    return _reference_cache["players"], _reference_cache["teams"]


STAT_KEYS = {
    "min": "Minutes",
    "poss": "Possessions",
    "off_rating": "Offensive Rating",
    "def_rating": "Defensive Rating",
    "net_rating": "Net Rating",
    "pace": "Pace",
    "pie": "PIE",
}


def average_stats(lineup_games):
    """Mean per appearance; used for displayed lineup and per-game averages."""
    result = {}
    for key, label in STAT_KEYS.items():
        values = [
            row.get("stats", {}).get(key)
            for row in lineup_games
            if row.get("stats", {}).get(key) is not None
        ]
        result[label] = round(mean(values), 2) if values else None
    return result


def possession_weighted_stats(lineup_rows):
    """
    Calculate combined statistics weighted by possessions.
    Possessions are summed; rate statistics are possession-weighted.
    """
    total_possessions = sum(
        row.get("stats", {}).get("poss") or 0 for row in lineup_rows
    )
    result = {"Possessions": round(total_possessions, 2)}
    metrics = {
        "off_rating": "Offensive Rating",
        "def_rating": "Defensive Rating",
        "net_rating": "Net Rating",
        "pace": "Pace",
        "pie": "PIE",
    }

    for key, label in metrics.items():
        weighted_values = [
            (row.get("stats", {}).get(key), row.get("stats", {}).get("poss") or 0)
            for row in lineup_rows
            if row.get("stats", {}).get(key) is not None
            and (row.get("stats", {}).get("poss") or 0) > 0
        ]
        weight_total = sum(weight for _, weight in weighted_values)
        result[label] = (
            round(sum(value * weight for value, weight in weighted_values) / weight_total, 2)
            if weight_total else None
        )
    return result


def build_lineup_profiles(all_lineup_games):
    """
    Build one profile per unique team + five-player combination.
    Similarity metrics use season-long possession-weighted averages so that
    short appearances do not count as much as longer, higher-possession ones.
    """
    grouped = defaultdict(list)
    for row in all_lineup_games:
        ids = row.get("player_ids") or []
        team_id = row.get("team_id")
        if team_id is not None and len(ids) == 5:
            grouped[(team_id, tuple(sorted(ids)))].append(row)

    profiles = []
    for (team_id, player_ids), games in grouped.items():
        weighted = possession_weighted_stats(games)
        appearance_averages = average_stats(games)
        profiles.append({
            "team_id": team_id,
            "player_ids": list(player_ids),
            "games": games,
            "games_played": len(games),
            "off_rating": weighted["Offensive Rating"],
            "def_rating": weighted["Defensive Rating"],
            "pace": weighted["Pace"],
            "pie": weighted["PIE"],
            "averages": appearance_averages,
            "total_minutes": round(sum(
                row.get("stats", {}).get("min") or 0 for row in games
            ), 2),
            "total_possessions": weighted["Possessions"],
        })
    return profiles


def find_similar_lineups(target_profile, profiles):
    """
    Rank every eligible candidate using standardized Euclidean distance
    across ORtg, DRtg, pace, and PIE. A candidate needs at least one recorded
    appearance and valid values for all four metrics.
    """
    metrics = ["off_rating", "def_rating", "pace", "pie"]
    if not target_profile or any(target_profile.get(metric) is None for metric in metrics):
        return []

    eligible = [
        profile for profile in profiles
        if profile["games_played"] >= 1
        and all(profile.get(metric) is not None for metric in metrics)
        and not (
            profile["team_id"] == target_profile["team_id"]
            and set(profile["player_ids"]) == set(target_profile["player_ids"])
        )
    ]
    if not eligible:
        return []

    stds = {
        metric: pstdev([profile[metric] for profile in eligible])
        for metric in metrics
    }

    distances = []
    for profile in eligible:
        distance_squared = 0.0
        for metric in metrics:
            if stds[metric] > 0:
                distance_squared += (
                    (profile[metric] - target_profile[metric]) / stds[metric]
                ) ** 2
        distances.append((sqrt(distance_squared), profile))

    distances.sort(key=lambda item: item[0])
    return distances


def find_exact_profile(profiles, team_id, player_ids):
    target = set(player_ids)
    return next((
        profile for profile in profiles
        if profile["team_id"] == team_id and set(profile["player_ids"]) == target
    ), None)


def get_team_results_against_profiles(team_id, all_lineup_games, opponent_profiles):
    opponent_game_ids = {
        row["game_id"]
        for profile in opponent_profiles
        for row in profile["games"]
        if row.get("game_id") is not None
    }
    return [
        row for row in all_lineup_games
        if row.get("team_id") == team_id and row.get("game_id") in opponent_game_ids
    ]


def aggregate_team_game_stats(lineup_rows):
    """Collapse lineup segments into one possession-weighted record per team-game."""
    by_game = defaultdict(list)
    for row in lineup_rows:
        if row.get("game_id") is not None:
            by_game[row["game_id"]].append(row)

    game_rows = []
    for game_id, rows in by_game.items():
        total_poss = sum((row.get("stats", {}).get("poss") or 0) for row in rows)
        total_min = sum((row.get("stats", {}).get("min") or 0) for row in rows)
        stats = {"min": total_min, "poss": total_poss}

        for metric in ("off_rating", "def_rating", "net_rating", "pace", "pie"):
            available = [
                (row.get("stats", {}).get(metric), row.get("stats", {}).get("poss") or 0)
                for row in rows
                if row.get("stats", {}).get(metric) is not None
            ]
            weight_total = sum(weight for _, weight in available)
            if available and weight_total:
                stats[metric] = sum(value * weight for value, weight in available) / weight_total
            elif available:
                stats[metric] = mean(value for value, _ in available)
            else:
                stats[metric] = None

        game_rows.append({"game_id": game_id, "stats": stats})
    return game_rows


def average_team_game_stats(lineup_rows):
    per_game = aggregate_team_game_stats(lineup_rows)
    return average_stats(per_game), len(per_game)

def build_team_game_baselines(all_rows):
    """
    Build team-level baselines from historical lineup records.
    Each team-game receives equal weight, rather than each lineup segment.
    """
    rows_by_team = defaultdict(list)

    for row in all_rows:
        team_id = row.get("team_id")
        if team_id is not None:
            rows_by_team[team_id].append(row)

    team_baselines = {}
    all_team_games = []

    for team_id, rows in rows_by_team.items():
        game_rows = aggregate_team_game_stats(rows)
        all_team_games.extend(game_rows)

        team_baselines[team_id] = {
            "off_rating": mean([
                row["stats"]["off_rating"]
                for row in game_rows
                if row["stats"].get("off_rating") is not None
            ]) if any(
                row["stats"].get("off_rating") is not None
                for row in game_rows
            ) else None,

            "def_rating": mean([
                row["stats"]["def_rating"]
                for row in game_rows
                if row["stats"].get("def_rating") is not None
            ]) if any(
                row["stats"].get("def_rating") is not None
                for row in game_rows
            ) else None,

            "pace": mean([
                row["stats"]["pace"]
                for row in game_rows
                if row["stats"].get("pace") is not None
            ]) if any(
                row["stats"].get("pace") is not None
                for row in game_rows
            ) else None,

            "games": len(game_rows),
        }

    league_baseline = {}

    for metric in ("off_rating", "def_rating", "pace"):
        values = [
            row["stats"].get(metric)
            for row in all_team_games
            if row["stats"].get(metric) is not None
        ]
        league_baseline[metric] = mean(values) if values else None

    return team_baselines, league_baseline



SIMULATION_SOURCE_WEIGHTS = {
    "baseline": 0.35,
    "lineup": 0.15,
    "similar": 0.25,
    "exact": 0.15,
    "h2h": 0.10,
}

def build_simulation_team_metrics(team_analysis, team_baseline, league_baseline):
    """
    Combine team baseline and matchup evidence.
    Historical signals are shrunk toward the team baseline according
    to the number of distinct games in their sample.
    """
    metrics = {}

    if not team_baseline:
        team_baseline = {}

    for metric in ("off_rating", "def_rating", "pace"):
        baseline = team_baseline.get(metric)
        if baseline is None:
            baseline = league_baseline.get(metric)

        if baseline is None:
            metrics[metric] = None
            continue

        sources = [
            ("baseline", baseline, None),
        ]

        if team_analysis:
            source_definitions = [
                (
                    "lineup",
                    team_analysis.get("lineup_averages", {}),
                    team_analysis.get("lineup_distinct_games", 0),
                ),
                (
                    "similar",
                    team_analysis.get("similar_lineup_averages", {}),
                    team_analysis.get("similar_games", 0),
                ),
                (
                    "exact",
                    team_analysis.get("opponent_exact_averages", {}),
                    team_analysis.get("opponent_exact_games", 0),
                ),
                (
                    "h2h",
                    team_analysis.get("h2h_averages", {}),
                    team_analysis.get("h2h_games", 0),
                ),
            ]

            labels = {
                "off_rating": "Offensive Rating",
                "def_rating": "Defensive Rating",
                "pace": "Pace",
            }

            for source_name, source_stats, sample_games in source_definitions:
                value = source_stats.get(labels[metric])

                if value is None or not sample_games:
                    continue

                # Require more games for a signal to approach its full value.
                reliability = sample_games / (sample_games + 6)

                adjusted_value = (
                    baseline + reliability * (value - baseline)
                )

                sources.append((
                    source_name,
                    adjusted_value,
                    sample_games,
                ))

        weighted_total = 0
        weight_sum = 0
        contributions = {}

        for source_name, value, sample_games in sources:
            weight = SIMULATION_SOURCE_WEIGHTS[source_name]
            weighted_total += value * weight
            weight_sum += weight

            contributions[source_name] = {
                "value": round(value, 2),
                "weight": weight,
                "games": sample_games,
            }

        metrics[metric] = round(weighted_total / weight_sum, 2)

        if metric == "off_rating":
            metrics["offense_evidence"] = contributions
        elif metric == "def_rating":
            metrics["defense_evidence"] = contributions

    return metrics



def simulate_nba_game(home_metrics, away_metrics, league_baseline, simulations=20000):
    """
    Run Monte Carlo simulations using projected offensive and defensive
    efficiency, pace, and a small home-court adjustment.
    """

    league_off = league_baseline.get("off_rating") or 115
    league_def = league_baseline.get("def_rating") or 115
    league_pace = league_baseline.get("pace") or 100

    def get_value(metrics, key, fallback):
        value = metrics.get(key)
        return value if value is not None else fallback

    home_off = get_value(home_metrics, "off_rating", league_off)
    home_def = get_value(home_metrics, "def_rating", league_def)
    home_pace = get_value(home_metrics, "pace", league_pace)

    away_off = get_value(away_metrics, "off_rating", league_off)
    away_def = get_value(away_metrics, "def_rating", league_def)
    away_pace = get_value(away_metrics, "pace", league_pace)

    # Average both teams' pace estimates.
    expected_possessions = (home_pace + away_pace) / 2

    # Estimate each team's efficiency against the opposing defense.
    home_efficiency = (
        league_off
        + (home_off - league_off)
        - (away_def - league_def)
    )

    away_efficiency = (
        league_off
        + (away_off - league_off)
        - (home_def - league_def)
    )

    # Small initial home-court advantage, to be calibrated through backtesting.
    home_efficiency += 1.5 * 100 / expected_possessions

    home_scores = []
    away_scores = []
    margins = []
    totals = []

    for _ in range(simulations):
        # Shared game pace introduces some variation in possessions.
        possessions = max(
            85,
            random.gauss(expected_possessions, 3.5)
        )

        # Scoring variation increases with the number of possessions.
        scoring_sd = sqrt(possessions) * 1.15

        home_score = round(random.gauss(
            possessions * home_efficiency / 100,
            scoring_sd
        ))

        away_score = round(random.gauss(
            possessions * away_efficiency / 100,
            scoring_sd
        ))

        home_score = max(70, min(180, home_score))
        away_score = max(70, min(180, away_score))

        home_scores.append(home_score)
        away_scores.append(away_score)

        margins.append(home_score - away_score)
        totals.append(home_score + away_score)

    home_wins = sum(1 for margin in margins if margin > 0)
    away_wins = sum(1 for margin in margins if margin < 0)
    ties = simulations - home_wins - away_wins

    # Group margins into five-point buckets for the histogram.
    margin_distribution = []

    for lower in range(-30, 35, 5):
        upper = lower + 4
        count = sum(
            1 for margin in margins
            if lower <= margin <= upper
        )

        margin_distribution.append({
            "label": f"{lower:+d} to {upper:+d}",
            "lower": lower,
            "upper": upper,
            "count": count,
            "percentage": round(count / simulations * 100, 2),
        })

    return {
        "simulations": simulations,
        "home_win_probability": round(home_wins / simulations * 100, 1),
        "away_win_probability": round(away_wins / simulations * 100, 1),
        "tie_probability": round(ties / simulations * 100, 1),
        "home_projected_score": round(mean(home_scores), 1),
        "away_projected_score": round(mean(away_scores), 1),
        "projected_total": round(mean(totals), 1),
        "projected_margin": round(mean(margins), 1),
        "projected_possessions": round(expected_possessions, 1),
        "home_median_score": round(sorted(home_scores)[simulations // 2], 1),
        "away_median_score": round(sorted(away_scores)[simulations // 2], 1),
        "margin_distribution": margin_distribution,
    }




def analyze_team(team_id, team_name, lineup, opponent_team_id, opponent_lineup,
                 profiles, all_rows, similar_profiles, similar_rows,
                 player_names, team_names, injuries):
    player_ids = [player["player_id"] for player in lineup["players"]]
    own_profile = find_exact_profile(profiles, team_id, player_ids)
    own_games = own_profile["games"] if own_profile else []
    own_averages = average_stats(own_games)
    own_total_minutes = own_profile["total_minutes"] if own_profile else 0

    opponent_ids = [player["player_id"] for player in opponent_lineup["players"]]
    opponent_profile = find_exact_profile(profiles, opponent_team_id, opponent_ids)

    exact_results = (
        get_team_results_against_profiles(team_id, all_rows, [opponent_profile])
        if opponent_profile else []
    )
    exact_averages, exact_game_count = average_team_game_stats(exact_results)

    # Fallback: all games this season in which both teams have lineup records.
    opponent_game_ids = {
        row["game_id"] for row in all_rows
        if row.get("team_id") == opponent_team_id and row.get("game_id") is not None
    }
    h2h_rows = [
        row for row in all_rows
        if row.get("team_id") == team_id and row.get("game_id") in opponent_game_ids
    ]
    h2h_averages, h2h_game_count = average_team_game_stats(h2h_rows)
    h2h_averages.pop("Minutes", None)

    
    # -----------------------------------------------------
    # Similar-opponent-lineup scouting report
    # Uses ONLY the selected NBA season (2026-27).
    # -----------------------------------------------------

    # Find the opponent's exact lineup profile using 2026-27 data only.
    similar_opponent_profile = find_exact_profile(
        similar_profiles, opponent_team_id, opponent_ids
    )

    # Candidate pool: every unique opposing five-man lineup that
    # appeared in at least one 2026-27 game played by this card's team.
    # Only consider opposing lineup appearances against this team
    # where the lineup played at least 5 minutes in that game.
        # Identify all 2026-27 games played by the team on this card.
    card_team_game_ids = {
        row["game_id"] for row in similar_rows
        if row.get("team_id") == team_id
        and row.get("game_id") is not None
    }
    qualifying_opponent_rows = [
        row for row in similar_rows
        if row.get("team_id") != team_id
        and row.get("game_id") in card_team_game_ids
        and (row.get("stats", {}).get("min") or 0)
            >= MIN_SIMILAR_LINEUP_MINUTES
    ]

    # Identify unique lineups from qualifying appearances.
    candidate_keys = {
        (
            row["team_id"],
            tuple(sorted(row.get("player_ids") or []))
        )
        for row in qualifying_opponent_rows
        if row.get("team_id") is not None
        and len(row.get("player_ids") or []) == 5
    }

    # Keep their full 2026-27 season profiles for similarity calculations.
    candidate_profiles = [
        profile for profile in similar_profiles
        if (
            profile["team_id"],
            tuple(sorted(profile["player_ids"]))
        ) in candidate_keys
    ]

    # Rank candidates by similarity to the opponent's starting lineup.
    ranked_similar = (
        find_similar_lineups(
            similar_opponent_profile, candidate_profiles
        )
        if similar_opponent_profile else []
    )

    # Select the closest 10% of eligible lineups.
    selected_count = (
        max(1, ceil(len(ranked_similar) * SIMILAR_LINEUP_PERCENTAGE))
        if ranked_similar else 0
    )
    similar = ranked_similar[:selected_count]

        # Identify qualifying games where selected lineups played
    # at least 5 minutes against this team.
    selected_keys = {
        (
            profile["team_id"],
            tuple(sorted(profile["player_ids"]))
        )
        for distance, profile in similar
    }

    similar_game_ids = {
        row["game_id"]
        for row in qualifying_opponent_rows
        if (
            row["team_id"],
            tuple(sorted(row.get("player_ids") or []))
        ) in selected_keys
    }

    # Aggregate the card team's own lineup records from those games.
    card_team_similar_rows = [
        row for row in similar_rows
        if row.get("team_id") == team_id
        and row.get("game_id") in similar_game_ids
    ]

    similar_averages = possession_weighted_stats(card_team_similar_rows)
    similar_total_possessions = similar_averages["Possessions"]

    similar_total_minutes = round(sum(
        row.get("stats", {}).get("min") or 0
        for row in card_team_similar_rows
    ), 2)

    similar_game_count = len(similar_game_ids)

    return {
        "team_name": team_name,
        "lineup_source": lineup["source"],
        "lineup_status": lineup["status"],
        "players": lineup["players"],
        "lineup_games": len(own_games),
        "lineup_distinct_games": len({
            row.get("game_id")
            for row in own_games
            if row.get("game_id") is not None
        }),
        "lineup_averages": own_averages,
        "lineup_total_minutes": own_total_minutes,
        "lineup_avg_minutes": own_averages.get("Minutes"),
        "opponent_exact_games": exact_game_count,
        "opponent_exact_averages": exact_averages,
        "h2h_games": h2h_game_count,
        "h2h_averages": h2h_averages,
        "show_h2h_fallback": exact_game_count == 0 and h2h_game_count > 0,
        "similar_games": similar_game_count,
        "similar_lineup_count": len(similar),
        "similar_profiles_checked": len(ranked_similar),
        "similar_lineup_averages": similar_averages,
        "similar_total_possessions": similar_total_possessions,
        "similar_total_minutes": similar_total_minutes,
        "has_historical_profile": own_profile is not None,
        "has_opponent_profile": opponent_profile is not None,
        "injuries": injuries,
    }


def get_player_season_averages(player_id, season):
    """Retrieve a player's regular-season averages for one season."""
    rows = get_all_pages(
        SEASON_AVERAGES_URL,
        {
            "season": season,
            "season_type": "regular",
            "type": "base",
            "player_ids[]": player_id,
            "per_page": 100,
        }
    )
    if not rows:
        return None
    return {
        "season": season,
        "stats": rows[0].get("stats", {}),
        "player": rows[0].get("player", {}),
    }


def get_player_game_logs(player_id, seasons):
    """Retrieve individual game stats for a player across multiple seasons."""
    return get_all_pages(
        PLAYER_STATS_URL,
        {
            "player_ids[]": player_id,
            "seasons[]": list(seasons),
            "season_type": "regular",
            "per_page": 100,
        }
    )


def get_player_shot_chart(player_id, seasons):
    """Retrieve all regular-season shot attempts for a player."""
    return get_all_pages(
        SHOT_CHARTS_URL,
        {
            "player_ids[]": player_id,
            "seasons[]": list(seasons),
            "season_type": "regular",
            "per_page": 100,
        }
    )


def get_player_games_against_opponent(game_logs, opponent_team_id):
    """Filter a player's game logs to games against a specific opponent."""
    opponent_games = []

    for row in game_logs:
        game = row.get("game") or {}
        team = row.get("team") or {}
        home_team_id = game.get("home_team_id")
        visitor_team_id = game.get("visitor_team_id")
        player_team_id = team.get("id")

        if opponent_team_id not in (home_team_id, visitor_team_id):
            continue

        if player_team_id == home_team_id:
            opponent_id = visitor_team_id
            player_score = game.get("home_team_score")
            opponent_score = game.get("visitor_team_score")
        elif player_team_id == visitor_team_id:
            opponent_id = home_team_id
            player_score = game.get("visitor_team_score")
            opponent_score = game.get("home_team_score")
        else:
            continue

        if opponent_id != opponent_team_id:
            continue

        stats = {
            "date": game.get("date"),
            "season": game.get("season"),
            "opponent_team_id": opponent_id,
            "player_score": player_score,
            "opponent_score": opponent_score,
            "result": (
                "W" if player_score > opponent_score
                else "L" if player_score < opponent_score else "T"
            ) if player_score is not None and opponent_score is not None else "—",
            "min": row.get("min"),
            "pts": row.get("pts"),
            "reb": row.get("reb"),
            "ast": row.get("ast"),
            "stl": row.get("stl"),
            "blk": row.get("blk"),
            "turnover": row.get("turnover"),
            "fgm": row.get("fgm"),
            "fga": row.get("fga"),
            "fg_pct": row.get("fg_pct"),
            "fg3m": row.get("fg3m"),
            "fg3a": row.get("fg3a"),
            "fg3_pct": row.get("fg3_pct"),
            "ftm": row.get("ftm"),
            "fta": row.get("fta"),
            "ft_pct": row.get("ft_pct"),
            "plus_minus": row.get("plus_minus"),
        }
        opponent_games.append(stats)

    opponent_games.sort(key=lambda game: game.get("date") or "", reverse=True)
    return opponent_games


def build_player_profile_data(player_id, opponent_team_id):
    """Build all data needed for an individual player profile."""
    season_averages = [
        get_player_season_averages(player_id, season) for season in SEASONS
    ]
    season_averages = [row for row in season_averages if row is not None]

    game_logs = get_player_game_logs(player_id, SEASONS)
    shot_chart = get_player_shot_chart(player_id, SEASONS)
    print(f"Retrieved {len(shot_chart)} shots for player {player_id}")

    opponent_games = get_player_games_against_opponent(game_logs, opponent_team_id)
    opponent_games_by_season = {
        season: [
            game for game in opponent_games if game.get("season") == season
        ]
        for season in SEASONS
    }

    player = {}
    for row in game_logs:
        if row.get("player"):
            player = row["player"]
            break
    if not player and season_averages:
        player = season_averages[0].get("player", {})

    _, team_names = get_reference_data([])

    return {
        "player_id": player_id,
        "player": player,
        "player_name": (
            f'{player.get("first_name", "")} {player.get("last_name", "")}'
        ).strip() or f"Player {player_id}",
        "opponent_team_id": opponent_team_id,
        "opponent_team_name": team_names.get(
            opponent_team_id, f"Team {opponent_team_id}"
        ),
        "season_averages": season_averages,
        "opponent_games": opponent_games,
        "opponent_games_by_season": opponent_games_by_season,
        "shot_chart": shot_chart,
    }


def build_dashboard_data(game_date):
    games = get_games(game_date)
    if not games:
        return {
            "date": game_date,
            "games": [],
            "message": "No NBA games found for this date.",
        }

    all_rows = get_season_lineup_stats(SEASONS)

    # Existing profiles continue using both 2025 and 2026.
    profiles = build_lineup_profiles(all_rows)

    # Similar-lineup scouting uses only the 2026-27 NBA season.
    similar_season_game_ids = get_game_ids_for_season(2026)

    similar_rows = [
        row for row in all_rows
        if row.get("game_id") is not None
        and int(row["game_id"]) in similar_season_game_ids
    ]

    similar_profiles = build_lineup_profiles(similar_rows)

    print(
        f"Similar-lineup data: {len(similar_rows)} records "
        f"from the 2026-27 season."
    )

    all_player_ids = {
        int(player_id)
        for row in all_rows
        for player_id in (row.get("player_ids") or [])
    }
    player_names, team_names = get_reference_data(all_player_ids)

    dashboard_games = []
    for game in games:
        home_team_id = game["home_team_id"]
        away_team_id = game["away_team_id"]

        injuries_by_team = get_team_injuries(
            game_date, [home_team_id, away_team_id]
        )

        actual = game.get("actual_lineups") or []
        projected = game.get("projected_lineups") or []
        lineups = normalize_team_lineups(actual, projected)
        home_lineup = lineups.get(home_team_id)
        away_lineup = lineups.get(away_team_id)

        view = {
            **game,
            "home": None,
            "away": None,
            "lineups_available": bool(home_lineup and away_lineup),
        }

        if view["lineups_available"]:
            view["home"] = analyze_team(
                home_team_id, game["home_team"], home_lineup,
                away_team_id, away_lineup, profiles, all_rows,
                similar_profiles, similar_rows,
                player_names, team_names,
                injuries_by_team.get(str(home_team_id), []),
            )
            view["away"] = analyze_team(
                away_team_id, game["away_team"], away_lineup,
                home_team_id, home_lineup, profiles, all_rows,
                similar_profiles, similar_rows,
                player_names, team_names,
                injuries_by_team.get(str(away_team_id), []),
            )

        dashboard_games.append(view)

    return {
        "date": game_date,
        "games": dashboard_games,
        "message": None,
        "seasons": SEASONS,
        "lineup_records": len(all_rows),
    }

@app.route("/simulate/<int:game_id>")
def simulate_game(game_id):
    """Generate a Monte Carlo simulation for one scheduled NBA game."""

    default_date = datetime.now(LOCAL_TZ).date().isoformat()
    game_date = request.args.get("date", default_date)

    try:
        dashboard = build_dashboard_data(game_date)

        game = next(
            (
                item for item in dashboard.get("games", [])
                if int(item.get("game_id", -1)) == game_id
            ),
            None,
        )

        if not game:
            return "Game not found for the selected date.", 404

        all_rows = get_season_lineup_stats(SEASONS)

        team_baselines, league_baseline = build_team_game_baselines(
            all_rows
        )

        home_id = int(game["home_team_id"])
        away_id = int(game["away_team_id"])

        home_metrics = build_simulation_team_metrics(
            game.get("home"),
            team_baselines.get(home_id),
            league_baseline,
        )

        away_metrics = build_simulation_team_metrics(
            game.get("away"),
            team_baselines.get(away_id),
            league_baseline,
        )

        simulation = simulate_nba_game(
            home_metrics,
            away_metrics,
            league_baseline,
            simulations=10000,
        )

        return render_template(
            "simulation.html",
            game=game,
            simulation=simulation,
            game_date=game_date,
            home_metrics=home_metrics,
            away_metrics=away_metrics,
            error=None,
        )

    except Exception as exc:
        app.logger.exception("Game simulation failed")
        return render_template(
            "simulation.html",
            game=None,
            simulation=None,
            home_metrics=None,
            away_metrics=None,
            error=f"Simulation error: {exc}",
        ), 500


@app.route("/player/<int:player_id>/<int:opponent_team_id>")
def player_profile(player_id, opponent_team_id):
    try:
        profile = build_player_profile_data(player_id, opponent_team_id)
        return render_template("player.html", profile=profile, error=None)
    except requests.HTTPError as exc:
        detail = exc.response.text[:500] if exc.response is not None else str(exc)
        return render_template(
            "player.html",
            profile=None,
            error=f"Ball Don't Lie API error: {detail}",
        ), 502
    except (requests.RequestException, RuntimeError, ValueError, KeyError) as exc:
        return render_template(
            "player.html", profile=None, error=str(exc)
        ), 500


@app.route("/")
def index():
    """Show a lightweight landing page before retrieving lineup data."""
    default_date = datetime.now(LOCAL_TZ).date().isoformat()
    return render_template("landing.html", default_date=default_date)


@app.route("/analyze")
def analyze():
    """Retrieve and display the requested NBA lineup matchup data."""
    default_date = datetime.now(LOCAL_TZ).date().isoformat()
    game_date = request.args.get("date", default_date)

    try:
        dashboard = build_dashboard_data(game_date)
        return render_template("index.html", dashboard=dashboard, error=None)
    except Exception as exc:
        app.logger.exception("Dashboard data retrieval failed")
        return render_template(
            "index.html",
            dashboard=None,
            error=f"Dashboard data error: {exc}",
        ), 500


if __name__ == "__main__":
    app.run(debug=True)
