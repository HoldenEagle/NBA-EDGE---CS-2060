
output "bucket_name" {
  description = "NBA-EDGE raw S3 bucket name"
  value       = aws_s3_bucket.nba_edge_raw.bucket
}

output "bucket_arn" {
  description = "NBA-EDGE raw S3 bucket ARN"
  value       = aws_s3_bucket.nba_edge_raw.arn
}
