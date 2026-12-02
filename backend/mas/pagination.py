"""Opaque keyset cursors bound to one record-list scope."""

import base64
import binascii
import json

from .config import DomainError


def encode(scope, row):
    value = [1, *scope, row['created_at'], row['id']]
    return base64.urlsafe_b64encode(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).decode('ascii').rstrip('=')


def decode(cursor, scope):
    if cursor is None or cursor == '':
        return None
    try:
        if not isinstance(cursor, str) or len(cursor) > 4096:
            raise ValueError
        value = json.loads(base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True))
        if (not isinstance(value, list) or len(value) != 6 or value[:4] != [1, *scope]
                or any(not isinstance(item, str) or not item for item in value[4:])):
            raise ValueError
        return value[4], value[5]
    except (ValueError, TypeError, UnicodeError, binascii.Error) as error:
        raise DomainError('分页游标无效或查询范围已变化，请从首屏重新读取') from error
