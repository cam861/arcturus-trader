"""Create the local development bucket once. Never initialize an external endpoint."""

import os
from pathlib import Path

from botocore.exceptions import ClientError

from .storage import _client


def main():
    bucket = os.environ["S3_BUCKET"]
    client = _client(
        {
            "endpoint": "http://rustfs:9000",
            "bucket": bucket,
            "access_key": Path("/run/secrets/access_key").read_text().strip(),
            "secret": Path("/run/secrets/secret").read_text().strip(),
        }
    )
    try:
        client.head_bucket(Bucket=bucket)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
        client.create_bucket(Bucket=bucket)
    client.head_bucket(Bucket=bucket)


if __name__ == "__main__":
    main()
