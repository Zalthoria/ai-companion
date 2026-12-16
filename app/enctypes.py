"""SQLAlchemy column types that encrypt transparently via app.crypto."""

import json

from sqlalchemy import LargeBinary, Text
from sqlalchemy.types import TypeDecorator

from . import crypto


class EncryptedText(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return crypto.encrypt_str(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return crypto.decrypt_str(value)


class EncryptedJSON(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return crypto.encrypt_str(json.dumps(value, ensure_ascii=False))

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return json.loads(crypto.decrypt_str(value))


class EncryptedBytes(TypeDecorator):
    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return crypto.encrypt_bytes(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return crypto.decrypt_bytes(value)
