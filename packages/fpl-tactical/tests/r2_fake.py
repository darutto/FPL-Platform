"""In-memory R2 for tests: no network, no boto3. Honours If-Match / If-None-Match on put_object like R2 does, and
refuses delete_object (the publisher must never delete: R2 has no conditional delete).
"""

from __future__ import annotations

import hashlib
import io


class FakeClientError(Exception):
    """The shape botocore raises: ``response["Error"]["Code"]`` and the HTTP status."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


def etag_of(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()  # noqa: S324 -- a stand-in for R2's content ETag


class FakeR2:
    """Dict-backed bucket: key -> bytes."""

    def __init__(self, objects=None):
        self.objects: dict[str, bytes] = dict(objects or {})
        self.uploaded: list[str] = []              # data keys written (the lock key is not listed)
        self.puts: list[dict] = []                 # every put_object call: Key, IfMatch, IfNoneMatch
        self.before_put: dict[str, object] = {}    # key -> callable run just before that put (a racing writer)
        self.fail_put: dict[str, Exception] = {}   # key -> error raised by put_object
        self.fail_get: set[str] = set()
        self.fail_head: set[str] = set()
        self.heads: list[str] = []

    # ---- the file helpers the old code used
    def upload_file(self, path, bucket, key):
        self.objects[key] = open(path, "rb").read()
        self.uploaded.append(key)

    def download_file(self, bucket, key, dest):
        if key not in self.objects:
            raise FileNotFoundError(key)
        open(dest, "wb").write(self.objects[key])

    # ---- what the conditional publisher uses
    def head_object(self, Bucket, Key):  # noqa: N803
        self.heads.append(Key)
        if Key in self.fail_head:
            raise FakeClientError("InternalError", 500)
        if Key not in self.objects:
            raise FakeClientError("404", 404)
        return {"ETag": f'"{etag_of(self.objects[Key])}"', "ContentLength": len(self.objects[Key])}

    def get_object(self, Bucket, Key):  # noqa: N803
        if Key in self.fail_get:
            raise FakeClientError("InternalError", 500)
        if Key not in self.objects:
            raise FakeClientError("NoSuchKey", 404)
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": f'"{etag_of(self.objects[Key])}"'}

    def put_object(self, Bucket, Key, Body, IfMatch=None, IfNoneMatch=None):  # noqa: N803
        self.puts.append({"Key": Key, "IfMatch": IfMatch, "IfNoneMatch": IfNoneMatch})
        if Key in self.before_put:
            self.before_put.pop(Key)()
        if Key in self.fail_put:
            raise self.fail_put[Key]
        present = Key in self.objects
        if IfNoneMatch == "*" and present:
            raise FakeClientError("PreconditionFailed", 412)
        if IfMatch is not None and (not present or etag_of(self.objects[Key]) != IfMatch.strip('"')):
            raise FakeClientError("PreconditionFailed", 412)
        self.objects[Key] = bytes(Body)
        if not Key.endswith("_publish.lock"):
            self.uploaded.append(Key)
        return {"ETag": f'"{etag_of(self.objects[Key])}"'}

    def delete_object(self, Bucket, Key):  # noqa: N803
        raise AssertionError("the publisher must not delete: R2 has no conditional DeleteObject")
