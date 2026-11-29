
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  required_version = ">= 1.5.0"
}

provider "aws" {
  region = var.aws_region
}

# Create the raw NBA data bucket
resource "aws_s3_bucket" "nba_edge_raw" {
  bucket = var.bucket_name

  tags = {
    Name        = "NBA-EDGE-Raw-Data"
    Project     = "NBA-EDGE"
    Environment = "Development"
    Purpose     = "Raw NBA API data storage"
  }
}

# Keep previous versions of objects
resource "aws_s3_bucket_versioning" "raw_versioning" {
  bucket = aws_s3_bucket.nba_edge_raw.id

  versioning_configuration {
    status = "Enabled"
  }
}

# Encrypt stored data
resource "aws_s3_bucket_server_side_encryption_configuration" "raw_encryption" {
  bucket = aws_s3_bucket.nba_edge_raw.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Prevent public access
resource "aws_s3_bucket_public_access_block" "raw_public_access" {
  bucket = aws_s3_bucket.nba_edge_raw.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
