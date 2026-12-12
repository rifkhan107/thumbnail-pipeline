import json
import logging
import os
from urllib.parse import unquote_plus

import boto3

sqs = boto3.client("sqs")

QUEUE_URL = os.environ["QUEUE_URL"]
MAX_BYTES = int(os.environ.get("MAX_BYTES", 10 * 1024 * 1024))
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
THUMBNAIL_SIZES = [128, 512]

log = logging.getLogger()
log.setLevel(logging.INFO)


def handler(event, context):
    queued, skipped = 0, 0

    for record in event.get("Records", []):
        bucket = record["s3"]["bucket"]["name"]
        # S3 URL-encodes keys in events ("my photo.jpg" -> "my+photo.jpg")
        key = unquote_plus(record["s3"]["object"]["key"])
        size = record["s3"]["object"].get("size", 0)
        ext = os.path.splitext(key)[1].lower()

        if ext not in ALLOWED_EXTENSIONS:
            log.info("Skipping %s: unsupported file type", key)
            skipped += 1
            continue

        if size == 0 or size > MAX_BYTES:
            log.info("Skipping %s: size %d bytes is out of range", key, size)
            skipped += 1
            continue

        job = {
            "bucket": bucket,
            "key": key,
            "sizes": THUMBNAIL_SIZES,
        }
        sqs.send_message(QueueUrl=QUEUE_URL, MessageBody=json.dumps(job))
        log.info("Queued job for s3://%s/%s", bucket, key)
        queued += 1

    return {"queued": queued, "skipped": skipped}
