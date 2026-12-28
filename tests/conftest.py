"""In-memory S3 transport for the ordinary offline suite."""

import io
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

from trader import storage


class Bucket:
    def __init__(self):
        self.objects = {}

    def head_bucket(self, *, Bucket):
        return {}

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch):
        assert IfNoneMatch == "*"
        if Key in self.objects:
            raise ClientError({"ResponseMetadata": {"HTTPStatusCode": 412}}, "PutObject")
        self.objects[Key] = Body

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        body = self.objects[Key]
        return {"ContentLength": len(body), "Body": io.BytesIO(body)}

    def get_paginator(self, method):
        assert method == "list_objects_v2"
        return self

    def paginate(self, *, Bucket, Prefix):
        for key, body in self.objects.items():
            if key.startswith(Prefix):
                yield {"Contents": [{"Key": key, "Size": len(body)}]}


@pytest.fixture
def store(monkeypatch):
    connection = Bucket(), "test-bucket", uuid4().hex
    monkeypatch.setattr(storage, "_connection", lambda: connection)
    return storage.Store()
