import io
import json
import logging
import os
import posixpath
import signal
import time

import boto3
from PIL import Image, ImageOps

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("worker")

QUEUE_URL = os.environ["QUEUE_URL"]
OUTPUT_PREFIX = os.environ.get("OUTPUT_PREFIX", "thumbnails/")
# Optional extra delay per job, to simulate heavier work (e.g. video
# transcoding) when load-testing autoscaling. 0 = off.
SIMULATED_WORK_SECONDS = float(os.environ.get("SIMULATED_WORK_SECONDS", "0"))

sqs = boto3.client("sqs")
s3 = boto3.client("s3")

running = True


def stop(signum, frame):
    # Kubernetes sends SIGTERM before killing the pod. Finish the current
    # batch, then exit cleanly instead of dropping work mid-flight.
    global running
    running = False
    log.info("SIGTERM received, finishing current batch and shutting down")


signal.signal(signal.SIGTERM, stop)


def make_thumbnails(bucket, key, sizes):
    data = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    name = posixpath.splitext(posixpath.basename(key))[0]

    with Image.open(io.BytesIO(data)) as src:
        # Respect camera orientation, and convert to RGB so we can save as JPEG
        img = ImageOps.exif_transpose(src).convert("RGB")

    for size in sizes:
        thumb = img.copy()
        thumb.thumbnail((size, size))
        buf = io.BytesIO()
        thumb.save(buf, "JPEG", quality=85)
        buf.seek(0)

        # Deterministic output key: processing the same message twice just
        # overwrites the same file, so duplicates are harmless (idempotent).
        out_key = f"{OUTPUT_PREFIX}{size}/{name}.jpg"
        s3.put_object(Bucket=bucket, Key=out_key, Body=buf, ContentType="image/jpeg")


def main():
    log.info("Worker started, polling %s", QUEUE_URL)

    while running:
        resp = sqs.receive_message(
            QueueUrl=QUEUE_URL,
            MaxNumberOfMessages=10,
            WaitTimeSeconds=20,  # long polling: fewer empty responses, lower cost
            MessageSystemAttributeNames=["ApproximateReceiveCount"],
        )

        for msg in resp.get("Messages", []):
            attempt = msg.get("Attributes", {}).get("ApproximateReceiveCount", "?")
            try:
                job = json.loads(msg["Body"])
                make_thumbnails(job["bucket"], job["key"], job["sizes"])
                if SIMULATED_WORK_SECONDS:
                    time.sleep(SIMULATED_WORK_SECONDS)
                # Delete ONLY after success. On failure the message becomes
                # visible again after the visibility timeout and is retried.
                sqs.delete_message(QueueUrl=QUEUE_URL, ReceiptHandle=msg["ReceiptHandle"])
                log.info("Done: %s", job["key"])
            except Exception:
                log.exception("Failed message %s (attempt %s), leaving it for retry",
                              msg["MessageId"], attempt)

    log.info("Worker stopped")


if __name__ == "__main__":
    main()
