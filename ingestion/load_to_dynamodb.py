
import argparse
import json
from decimal import Decimal

import boto3


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

BUCKET_NAME = "nba-edge-raw-data-hre22-2026"
AWS_REGION = "us-east-1"

GAMES_TABLE = "nba-edge-games"
LINEUPS_TABLE = "nba-edge-lineups"
INJURIES_TABLE = "nba-edge-injuries"
REFERENCE_TABLE = "nba-edge-reference"

SEASONS = (2025, 2026)

s3 = boto3.client("s3", region_name=AWS_REGION)
dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)

games_table = dynamodb.Table(GAMES_TABLE)
lineups_table = dynamodb.Table(LINEUPS_TABLE)
injuries_table = dynamodb.Table(INJURIES_TABLE)
reference_table = dynamodb.Table(REFERENCE_TABLE)


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

def convert_numbers(value):
    """Convert Python floats to Decimal for DynamoDB."""

    if isinstance(value, float):
        return Decimal(str(value))

    if isinstance(value, dict):
        return {
            key: convert_numbers(item)
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [convert_numbers(item) for item in value]

    return value


def get_s3_json_files(prefix):
    """Read every JSON page under an S3 prefix."""

    paginator = s3.get_paginator("list_objects_v2")
    files = []

    for page in paginator.paginate(
        Bucket=BUCKET_NAME,
        Prefix=prefix,
    ):
        for obj in page.get("Contents", []):
            if obj["Key"].endswith(".json"):
                files.append(obj["Key"])

    return sorted(files)


def read_s3_records(prefix):
    """Read the data array from every JSON page."""

    files = get_s3_json_files(prefix)
    records = []

    print(f"\nReading {len(files)} files from:")
    print(prefix)

    for key in files:
        response = s3.get_object(
            Bucket=BUCKET_NAME,
            Key=key,
        )

        payload = json.loads(response["Body"].read())
        records.extend(payload.get("data", []))

    print(f"Records retrieved: {len(records)}")

    return records


def get_latest_run_prefix(dataset, partition, run_id):
    return (
        f"raw/{dataset}/"
        f"{partition}/"
        f"run_id={run_id}/"
    )


# --------------------------------------------------
# LOAD REFERENCE DATA
# --------------------------------------------------

def load_teams(run_id):
    print("\nLoading NBA teams...")

    prefix = f"raw/teams/run_id={run_id}/"
    records = read_s3_records(prefix)

    count = 0

    with reference_table.batch_writer() as batch:
        for team in records:
            team_id = team.get("id")

            if team_id is None:
                continue

            item = {
                **team,
                "pk": "TEAM",
                "sk": f"TEAM#{team_id}",
                "record_type": "team",
            }

            batch.put_item(Item=convert_numbers(item))
            count += 1

    print(f"Teams loaded: {count}")


def load_players(run_id):
    print("\nLoading NBA players...")

    prefix = f"raw/players/run_id={run_id}/"
    records = read_s3_records(prefix)

    count = 0

    with reference_table.batch_writer() as batch:
        for player in records:
            player_id = player.get("id")

            if player_id is None:
                continue

            item = {
                **player,
                "pk": "PLAYER",
                "sk": f"PLAYER#{player_id}",
                "record_type": "player",
            }

            batch.put_item(Item=convert_numbers(item))
            count += 1

    print(f"Players loaded: {count}")


# --------------------------------------------------
# LOAD GAMES
# --------------------------------------------------

def load_games(game_date, run_id):
    print("\nLoading games...")

    prefix = get_latest_run_prefix(
        "games",
        f"date={game_date}",
        run_id,
    )

    records = read_s3_records(prefix)
    count = 0

    with games_table.batch_writer() as batch:
        for game in records:
            game_id = str(game["id"])
            date = game["date"]

            item = {
                "pk": f"DATE#{date}",
                "sk": f"GAME#{game_id}",

                "gsi1pk": f"GAME#{game_id}",
                "gsi1sk": f"DATE#{date}",

                "game_id": game["id"],
                "date": date,
                "season": game.get("season"),
                "status": game.get("status"),
                "status_state": game.get("status_state"),

                "home_team": game.get("home_team"),
                "visitor_team": game.get("visitor_team"),

                "home_team_score": game.get("home_team_score"),
                "visitor_team_score": game.get("visitor_team_score"),

                "datetime": game.get("datetime"),
                "postseason": game.get("postseason"),
                "postponed": game.get("postponed"),
            }

            batch.put_item(Item=convert_numbers(item))
            count += 1

    print(f"Games loaded: {count}")


# --------------------------------------------------
# LOAD ACTUAL AND PROJECTED GAME LINEUPS
# --------------------------------------------------

def load_game_lineups(game_date, run_id):
    print("\nLoading actual and projected game lineups...")

    games_prefix = (
        f"raw/games/date={game_date}/run_id={run_id}/"
    )

    games = read_s3_records(games_prefix)

    total_projected = 0
    total_actual = 0

    for game in games:
        game_id = game["id"]

        projected_prefix = (
            f"raw/projected_lineups/date={game_date}/"
            f"game_id={game_id}/run_id={run_id}/"
        )

        projected = read_s3_records(projected_prefix)

        actual_prefix = (
            f"raw/actual_lineups/date={game_date}/"
            f"game_id={game_id}/run_id={run_id}/"
        )

        actual = read_s3_records(actual_prefix)

        games_table.update_item(
            Key={
                "pk": f"DATE#{game_date}",
                "sk": f"GAME#{game_id}",
            },
            UpdateExpression=(
                "SET projected_lineups = :projected, "
                "actual_lineups = :actual"
            ),
            ExpressionAttributeValues={
                ":projected": convert_numbers(projected),
                ":actual": convert_numbers(actual),
            },
        )

        total_projected += len(projected)
        total_actual += len(actual)

        print(
            f"Game {game_id}: "
            f"{len(projected)} projected team lineups, "
            f"{len(actual)} actual team lineups"
        )

    print(
        f"Lineups loaded: {total_projected} projected, "
        f"{total_actual} actual"
    )


# --------------------------------------------------
# LOAD HISTORICAL LINEUP STATISTICS
# --------------------------------------------------


def load_lineup_stats(run_id):
    print("\nLoading historical lineup statistics...")

    season_partition = "2025-2026"

    prefix = get_latest_run_prefix(
        "lineup_stats",
        f"seasons={season_partition}",
        run_id,
    )

    records = read_s3_records(prefix)

    count = 0

    with lineups_table.batch_writer() as batch:
        for lineup in records:
            team_id = str(lineup["team_id"])
            game_id = str(lineup["game_id"])

            player_ids = sorted(
                str(player_id)
                for player_id in lineup["player_ids"]
            )

            lineup_id = "#".join(player_ids)

            item = {
                "pk": f"SEASON#{season_partition}",

                "sk": (
                    f"TEAM#{team_id}"
                    f"#LINEUP#{lineup_id}"
                    f"#GAME#{game_id}"
                ),

                "gsi1pk": (
                    f"SEASON#{season_partition}"
                    f"#TEAM#{team_id}"
                ),

                "gsi1sk": (
                    f"LINEUP#{lineup_id}"
                    f"#GAME#{game_id}"
                ),

                "gsi2pk": (
                    f"SEASON#{season_partition}"
                    f"#TEAM#{team_id}"
                    f"#LINEUP#{lineup_id}"
                ),

                "gsi2sk": f"GAME#{game_id}",

                "lineup_record_id": lineup.get("id"),
                "game_id": lineup["game_id"],
                "team_id": lineup["team_id"],
                "player_ids": lineup["player_ids"],
                "stats": lineup.get("stats", {}),

                "season_partition": season_partition,
                "record_type": "historical",
            }

            batch.put_item(Item=convert_numbers(item))
            count += 1

    print(f"Total historical lineup records loaded: {count}")



# --------------------------------------------------
# LOAD INJURIES
# --------------------------------------------------

def load_injuries(game_date, run_id):
    print("\nLoading injuries...")

    prefix = f"raw/injuries/date={game_date}/"

    files = get_s3_json_files(prefix)

    files = [
        key for key in files
        if f"run_id={run_id}/" in key
    ]

    records = []

    print(f"\nReading {len(files)} injury files...")

    for key in files:
        response = s3.get_object(
            Bucket=BUCKET_NAME,
            Key=key,
        )

        payload = json.loads(response["Body"].read())
        records.extend(payload.get("data", []))

    print(f"Records retrieved: {len(records)}")

    count = 0

    with injuries_table.batch_writer() as batch:
        for injury in records:
            player = injury.get("player", {})

            player_id = player.get("id")
            team_id = player.get("team_id")

            if player_id is None or team_id is None:
                continue

            item = {
                "pk": f"DATE#{game_date}#TEAM#{team_id}",
                "sk": f"PLAYER#{player_id}",

                "gsi1pk": f"DATE#{game_date}",
                "gsi1sk": (
                    f"TEAM#{team_id}"
                    f"#PLAYER#{player_id}"
                ),

                "game_date": game_date,
                "team_id": team_id,
                "player_id": player_id,
                "player": player,
                "status": injury.get("status"),
                "description": injury.get("description"),
                "return_date": injury.get("return_date"),
            }

            batch.put_item(Item=convert_numbers(item))
            count += 1

    print(f"Injury records loaded: {count}")


# --------------------------------------------------
# MAIN
# --------------------------------------------------

def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--date",
        required=True,
        help="Game date, YYYY-MM-DD",
    )

    parser.add_argument(
        "--run-id",
        required=True,
        help="Ingestion run ID",
    )

    args = parser.parse_args()

    print("=" * 60)
    print("NBA-EDGE S3 TO DYNAMODB LOADER")
    print(f"Run ID: {args.run_id}")
    print(f"Game date: {args.date}")
    print("=" * 60)

    load_teams(args.run_id)
    load_players(args.run_id)

    load_games(args.date, args.run_id)
    load_game_lineups(args.date, args.run_id)
    load_lineup_stats(args.run_id)
    load_injuries(args.date, args.run_id)

    print("\n" + "=" * 60)
    print("DYNAMODB LOADING COMPLETED")
    print("=" * 60)


if __name__ == "__main__":
    main()
