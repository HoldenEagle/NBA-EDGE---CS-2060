
import argparse
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import boto3
import requests
from dotenv import load_dotenv


# ---------------------------------------------------------
# Configuration
# ---------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

BUCKET_NAME = "nba-edge-raw-data-hre22-2026"
AWS_REGION = "us-east-1"

SEASONS = (2025, 2026)
LOCAL_TZ = ZoneInfo("America/New_York")

GAMES_URL = "https://api.balldontlie.io/v1/games"
TEAMS_URL = "https://api.balldontlie.io/v1/teams"
PLAYERS_URL = "https://api.balldontlie.io/nba/v1/players"
LINEUPS_URL = "https://api.balldontlie.io/nba/v1/lineups"
PROJECTED_URL = "https://api.balldontlie.io/nba/v1/projected_lineups"
LINEUP_STATS_URL = "https://api.balldontlie.io/nba/v1/lineup_stats"
INJURIES_URL = "https://api.balldontlie.io/v1/player_injuries"

PLAYER_STATS_URL = "https://api.balldontlie.io/v1/stats"
SEASON_AVERAGES_URL = (
    "https://api.balldontlie.io/v1/season_averages/general"
)
SHOT_CHARTS_URL = "https://api.balldontlie.io/nba/v1/shot_charts"


# One ID for all files produced by this execution.
RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

session = requests.Session()

s3 = boto3.client("s3", region_name=AWS_REGION)


# CloudWatch logging
LOG_GROUP_NAME = "/nba-edge/ingestion"
LOG_STREAM_NAME = RUN_ID
cloudwatch = boto3.client("logs", region_name=AWS_REGION)
pending_log_events = []


def start_cloudwatch_logging():
    """Create a separate CloudWatch log stream for this ingestion run."""
    try:
        cloudwatch.create_log_stream(
            logGroupName=LOG_GROUP_NAME,
            logStreamName=LOG_STREAM_NAME,
        )
    except cloudwatch.exceptions.ResourceAlreadyExistsException:
        pass
    except Exception as exc:
        # Monitoring should never prevent ingestion from running.
        print(f"Warning: Could not initialize CloudWatch logging: {exc}")


def print_and_log(*args, **kwargs):
    """Print to the terminal and queue the same message for CloudWatch."""
    print(*args, **kwargs)
    sep = kwargs.get("sep", " ")
    end = kwargs.get("end", "\n")
    message = (sep.join(str(arg) for arg in args) + end).rstrip("\r\n")
    if message:
        pending_log_events.append({
            "timestamp": int(datetime.now(timezone.utc).timestamp() * 1000),
            "message": message,
        })
        # Send progress periodically so logs appear while ingestion is running.
        if len(pending_log_events) >= 50:
            flush_cloudwatch_logs()


def flush_cloudwatch_logs():
    """Send queued messages to CloudWatch in batches."""
    if not pending_log_events:
        return
    events = sorted(pending_log_events, key=lambda event: event["timestamp"])
    try:
        for start in range(0, len(events), 10000):
            cloudwatch.put_log_events(
                logGroupName=LOG_GROUP_NAME,
                logStreamName=LOG_STREAM_NAME,
                logEvents=events[start:start + 10000],
            )
        pending_log_events.clear()
    except Exception as exc:
        # Monitoring should never turn a successful ingestion into a failure.
        print(f"Warning: Could not send logs to CloudWatch: {exc}")





# ---------------------------------------------------------
# API and S3 helpers
# ---------------------------------------------------------

def get_headers():
    api_key = os.getenv("BALLDONTLIE_API_KEY")

    if not api_key:
        raise RuntimeError(
            "Missing BALLDONTLIE_API_KEY. Check your project .env file."
        )

    return {"Authorization": api_key}


def fetch_and_store(dataset, params=None, partition=None):
    """
    Fetch every page from an API endpoint and save each original
    JSON response to S3, including its pagination metadata.
    """

    page_params = dict(params or {})
    page_number = 1
    total_records = 0

    while True:
        response = session.get(
            dataset["url"],
            headers=get_headers(),
            params=page_params,
            timeout=60,
        )

        response.raise_for_status()

        # Preserve the complete original API response.
        payload = response.json()

        records = payload.get("data", [])
        total_records += len(records)

        # Build an organized, unique S3 object key.
        parts = [
            "raw",
            dataset["name"],
        ]

        if partition:
            parts.append(partition)

        parts.extend([
            f"run_id={RUN_ID}",
            f"page-{page_number:04d}.json",
        ])

        s3_key = "/".join(parts)

        s3.put_object(
            Bucket=BUCKET_NAME,
            Key=s3_key,
            Body=json.dumps(
                payload,
                indent=2,
                default=str,
            ).encode("utf-8"),
            ContentType="application/json",
        )

        print_and_log(
            f"Uploaded s3://{BUCKET_NAME}/{s3_key} "
            f"({len(records)} records)"
        )

        # Follow the API's cursor pagination.
        next_cursor = payload.get("meta", {}).get("next_cursor")

        if next_cursor is None:
            break

        page_params["cursor"] = next_cursor
        page_number += 1

    print_and_log(
        f"Finished {dataset['name']}: "
        f"{total_records} records across {page_number} page(s)"
    )

    return total_records


def ingest_dataset(name, url, params=None, partition=None):
    return fetch_and_store(
        dataset={
            "name": name,
            "url": url,
        },
        params=params,
        partition=partition,
    )


# ---------------------------------------------------------
# Reference data
# ---------------------------------------------------------

def ingest_teams():
    print_and_log("\nFetching teams...")

    return ingest_dataset(
        "teams",
        TEAMS_URL,
        params={"per_page": 100},
    )


def ingest_players():
    print_and_log("\nFetching players...")

    return ingest_dataset(
        "players",
        PLAYERS_URL,
        params={"per_page": 100},
    )


# ---------------------------------------------------------
# Historical lineup statistics
# ---------------------------------------------------------


def ingest_lineup_stats():
    print_and_log("\nFetching historical lineup statistics...")

    return ingest_dataset(
        "lineup_stats",
        LINEUP_STATS_URL,
        params={
            "seasons[]": list(SEASONS),
            "per_page": 100,
        },
        partition="seasons=2025-2026",
    )


# ---------------------------------------------------------
# Daily games, lineups, and injuries
# ---------------------------------------------------------

def ingest_games(game_date):
    print_and_log(f"\nFetching games for {game_date}...")

    return ingest_dataset(
        "games",
        GAMES_URL,
        params={
            "dates[]": game_date,
            "per_page": 100,
        },
        partition=f"date={game_date}",
    )


def ingest_game_lineups(game_date):
    """
    Retrieve games for the date, then actual and projected
    lineups for each game.
    """

    print_and_log(f"\nFetching lineups for games on {game_date}...")

    # Fetch the games again so we can identify their IDs and teams.
    response = session.get(
        GAMES_URL,
        headers=get_headers(),
        params={
            "dates[]": game_date,
            "per_page": 100,
        },
        timeout=60,
    )
    response.raise_for_status()

    games = response.json().get("data", [])

    # Handle pagination for the game lookup.
    page_params = {
        "dates[]": game_date,
        "per_page": 100,
    }

    while response.json().get("meta", {}).get("next_cursor") is not None:
        page_params["cursor"] = (
            response.json()["meta"]["next_cursor"]
        )
        response = session.get(
            GAMES_URL,
            headers=get_headers(),
            params=page_params,
            timeout=60,
        )
        response.raise_for_status()
        games.extend(response.json().get("data", []))

    team_ids = set()

    for game in games:
        home_team = game.get("home_team") or {}
        visitor_team = game.get("visitor_team") or {}

        if home_team.get("id"):
            team_ids.add(home_team["id"])

        if visitor_team.get("id"):
            team_ids.add(visitor_team["id"])

        game_id = game["id"]

        ingest_dataset(
            "actual_lineups",
            LINEUPS_URL,
            params={
                "game_ids": game_id,
                "per_page": 100,
            },
            partition=f"date={game_date}/game_id={game_id}",
        )

        ingest_dataset(
            "projected_lineups",
            PROJECTED_URL,
            params={
                "game_ids[]": game_id,
                "per_page": 100,
            },
            partition=f"date={game_date}/game_id={game_id}",
        )

    return sorted(team_ids)


def ingest_injuries(team_ids, game_date):
    print_and_log("\nFetching injury reports...")

    for team_id in team_ids:
        ingest_dataset(
            "injuries",
            INJURIES_URL,
            params={
                "team_ids[]": team_id,
                "per_page": 100,
            },
            partition=f"date={game_date}/team_id={team_id}",
        )


# ---------------------------------------------------------
# Optional player-specific historical data
# ---------------------------------------------------------

def ingest_player_data(player_ids):
    """
    Retrieve season averages, game logs, and shot charts
    for explicitly supplied player IDs.
    """

    for player_id in player_ids:
        print_and_log(f"\nFetching historical data for player {player_id}...")

        for season in SEASONS:
            ingest_dataset(
                "season_averages",
                SEASON_AVERAGES_URL,
                params={
                    "season": season,
                    "season_type": "regular",
                    "type": "base",
                    "player_ids[]": player_id,
                    "per_page": 100,
                },
                partition=f"season={season}/player_id={player_id}",
            )

        ingest_dataset(
            "player_game_logs",
            PLAYER_STATS_URL,
            params={
                "player_ids[]": player_id,
                "seasons[]": list(SEASONS),
                "season_type": "regular",
                "per_page": 100,
            },
            partition=f"player_id={player_id}/seasons=2025-2026",
        )

        ingest_dataset(
            "shot_charts",
            SHOT_CHARTS_URL,
            params={
                "player_ids[]": player_id,
                "seasons[]": list(SEASONS),
                "season_type": "regular",
                "per_page": 100,
            },
            partition=f"player_id={player_id}/seasons=2025-2026",
        )


# ---------------------------------------------------------
# Main ingestion workflow
# ---------------------------------------------------------

def run_ingestion(game_date, player_ids=None, include_reference=True):
    print_and_log("=" * 60)
    print_and_log("NBA-EDGE DATA INGESTION")
    print_and_log(f"Run ID: {RUN_ID}")
    print_and_log(f"Game date: {game_date}")
    print_and_log(f"S3 bucket: {BUCKET_NAME}")
    print_and_log("=" * 60)

    if include_reference:
        ingest_teams()
        ingest_players()

    ingest_lineup_stats()

    ingest_games(game_date)

    team_ids = ingest_game_lineups(game_date)

    if team_ids:
        ingest_injuries(team_ids, game_date)
    else:
        print_and_log("\nNo teams found for this date. Skipping injuries.")

    if player_ids:
        ingest_player_data(player_ids)

    print_and_log("\n" + "=" * 60)
    print_and_log("INGESTION COMPLETED SUCCESSFULLY")
    print_and_log(f"Run ID: {RUN_ID}")
    print_and_log("=" * 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="NBA-EDGE raw data ingestion"
    )

    parser.add_argument(
        "--date",
        default=datetime.now(LOCAL_TZ).date().isoformat(),
        help="Game date in YYYY-MM-DD format",
    )

    parser.add_argument(
        "--player-id",
        type=int,
        action="append",
        default=[],
        help="Optional player ID. Can be supplied multiple times.",
    )

    parser.add_argument(
        "--skip-reference",
        action="store_true",
        help="Skip the teams and players reference-data downloads.",
    )

    args = parser.parse_args()

    start_cloudwatch_logging()

    try:
        run_ingestion(
            game_date=args.date,
            player_ids=args.player_id,
            include_reference=not args.skip_reference,
        )
    except Exception:
        import traceback
        print_and_log("\nINGESTION FAILED")
        print_and_log(traceback.format_exc())
        raise
    finally:
        flush_cloudwatch_logs()
