
variable "aws_region" {
  description = "AWS region for NBA-EDGE"
  type        = string
  default     = "us-east-1"
}

variable "bucket_name" {
  description = "Globally unique S3 bucket name"
  type        = string
}
