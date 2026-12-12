"""Generate a burst of jobs without uploading N files from your machine.

Uploads one seed image to seed/ (outside the trigger prefix), then makes N
server-side copies into incoming/. Each copy fires the S3 event -> Lambda -> SQS.

Usage: python3 scripts/load_test.py <bucket> <seed-image> [count]
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import boto3

bucket, seed_path = sys.argv[1], sys.argv[2]
count = int(sys.argv[3]) if len(sys.argv) > 3 else 1000

s3 = boto3.client("s3")
seed_key = "seed/seed.jpg"
s3.upload_file(seed_path, bucket, seed_key)


def copy(i):
    s3.copy_object(
        Bucket=bucket,
        Key=f"incoming/load-{i:04d}.jpg",
        CopySource={"Bucket": bucket, "Key": seed_key},
    )


start = time.time()
with ThreadPoolExecutor(max_workers=32) as pool:
    list(pool.map(copy, range(1, count + 1)))
print(f"Created {count} uploads in {time.time() - start:.1f}s")
