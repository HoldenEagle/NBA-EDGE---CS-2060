
output "games_table_name" {
  value = aws_dynamodb_table.games.name
}

output "games_table_arn" {
  value = aws_dynamodb_table.games.arn
}

output "lineups_table_name" {
  value = aws_dynamodb_table.lineups.name
}

output "lineups_table_arn" {
  value = aws_dynamodb_table.lineups.arn
}

output "player_stats_table_name" {
  value = aws_dynamodb_table.player_stats.name
}

output "player_stats_table_arn" {
  value = aws_dynamodb_table.player_stats.arn
}

output "shot_charts_table_name" {
  value = aws_dynamodb_table.shot_charts.name
}

output "shot_charts_table_arn" {
  value = aws_dynamodb_table.shot_charts.arn
}

output "injuries_table_name" {
  value = aws_dynamodb_table.injuries.name
}

output "injuries_table_arn" {
  value = aws_dynamodb_table.injuries.arn
}
