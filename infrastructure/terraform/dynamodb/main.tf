
terraform {
  required_version = ">= 1.5.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

locals {
  common_tags = {
    Project     = "NBA-EDGE"
    Environment = "Development"
    ManagedBy   = "Terraform"
  }
}

# ---------------------------------------------------------
# 1. GAMES
# PK: DATE#YYYY-MM-DD
# SK: GAME#<game_id>
# ---------------------------------------------------------

resource "aws_dynamodb_table" "games" {
  name         = "nba-edge-games"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  attribute {
    name = "gsi1pk"
    type = "S"
  }

  attribute {
    name = "gsi1sk"
    type = "S"
  }

  global_secondary_index {
    name            = "game-id-index"
    hash_key        = "gsi1pk"
    range_key       = "gsi1sk"
    projection_type = "ALL"
  }

  deletion_protection_enabled = false

  server_side_encryption {
    enabled = true
  }

  point_in_time_recovery {
    enabled = false
  }

  tags = local.common_tags
}

# ---------------------------------------------------------
# 2. LINEUPS
# PK: SEASON#<season>
# SK: TEAM#<team_id>#LINEUP#<player_ids>#GAME#<game_id>
# ---------------------------------------------------------

resource "aws_dynamodb_table" "lineups" {
  name         = "nba-edge-lineups"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  attribute {
    name = "gsi1pk"
    type = "S"
  }

  attribute {
    name = "gsi1sk"
    type = "S"
  }

  attribute {
    name = "gsi2pk"
    type = "S"
  }

  attribute {
    name = "gsi2sk"
    type = "S"
  }

  # Retrieve all lineup records for a team and season.
  global_secondary_index {
    name            = "team-season-index"
    hash_key        = "gsi1pk"
    range_key       = "gsi1sk"
    projection_type = "ALL"
  }

  # Retrieve historical appearances of an exact five-player lineup.
  global_secondary_index {
    name            = "exact-lineup-index"
    hash_key        = "gsi2pk"
    range_key       = "gsi2sk"
    projection_type = "ALL"
  }

  deletion_protection_enabled = false

  server_side_encryption {
    enabled = true
  }

  point_in_time_recovery {
    enabled = false
  }

  tags = local.common_tags
}

# ---------------------------------------------------------
# 3. PLAYER STATS
# PK: PLAYER#<player_id>
# SK: SEASON#<season>#AVERAGES or GAME#<game_id>
# ---------------------------------------------------------

resource "aws_dynamodb_table" "player_stats" {
  name         = "nba-edge-player-stats"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  attribute {
    name = "gsi1pk"
    type = "S"
  }

  attribute {
    name = "gsi1sk"
    type = "S"
  }

  # Retrieve player statistics associated with a game.
  global_secondary_index {
    name            = "game-id-index"
    hash_key        = "gsi1pk"
    range_key       = "gsi1sk"
    projection_type = "ALL"
  }

  deletion_protection_enabled = false

  server_side_encryption {
    enabled = true
  }

  point_in_time_recovery {
    enabled = false
  }

  tags = local.common_tags
}

# ---------------------------------------------------------
# 4. SHOT CHARTS
# PK: PLAYER#<player_id>#SEASON#<season>
# SK: DATE#<date>#GAME#<game_id>#SHOT#<shot_number>
# ---------------------------------------------------------

resource "aws_dynamodb_table" "shot_charts" {
  name         = "nba-edge-shot-charts"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  attribute {
    name = "gsi1pk"
    type = "S"
  }

  attribute {
    name = "gsi1sk"
    type = "S"
  }

  # Retrieve shot attempts belonging to a particular game.
  global_secondary_index {
    name            = "game-id-index"
    hash_key        = "gsi1pk"
    range_key       = "gsi1sk"
    projection_type = "ALL"
  }

  deletion_protection_enabled = false

  server_side_encryption {
    enabled = true
  }

  point_in_time_recovery {
    enabled = false
  }

  tags = local.common_tags
}

# ---------------------------------------------------------
# 5. INJURIES
# PK: GAME#<game_id>
# SK: TEAM#<team_id>#PLAYER#<player_id>
# ---------------------------------------------------------

resource "aws_dynamodb_table" "injuries" {
  name         = "nba-edge-injuries"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  attribute {
    name = "gsi1pk"
    type = "S"
  }

  attribute {
    name = "gsi1sk"
    type = "S"
  }

  # Retrieve injuries for a particular date and team.
  global_secondary_index {
    name            = "date-team-index"
    hash_key        = "gsi1pk"
    range_key       = "gsi1sk"
    projection_type = "ALL"
  }

  deletion_protection_enabled = false

  server_side_encryption {
    enabled = true
  }

  point_in_time_recovery {
    enabled = false
  }

  tags = local.common_tags
}


# ---------------------------------------------------------
# 6. REFERENCE DATA
# PK: TEAM or PLAYER
# SK: TEAM#<team_id> or PLAYER#<player_id>
# ---------------------------------------------------------

resource "aws_dynamodb_table" "reference" {
  name         = "nba-edge-reference"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  deletion_protection_enabled = false

  server_side_encryption {
    enabled = true
  }

  point_in_time_recovery {
    enabled = false
  }

  tags = local.common_tags
}
