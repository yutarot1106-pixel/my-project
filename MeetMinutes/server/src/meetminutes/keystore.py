"""秘密情報の保管。Windowsでは資格情報マネージャー（DPAPIで保護）に入る。

環境変数があればそちらを優先する（テストや一時的な上書き用）。
"""

from __future__ import annotations

import os
import re
import secrets

SERVICE = "MeetMinutes"

DB_KEY = "db-key"
ANTHROPIC_API_KEY = "anthropic-api-key"
HF_TOKEN = "hf-token"

_ENV = {
    DB_KEY: "MEETMINUTES_DB_KEY",
    ANTHROPIC_API_KEY: "ANTHROPIC_API_KEY",
    HF_TOKEN: "HF_TOKEN",
}


def get_secret(name: str) -> str | None:
    env = os.environ.get(_ENV.get(name, ""))
    if env:
        return env
    import keyring

    return keyring.get_password(SERVICE, name)


def set_secret(name: str, value: str) -> None:
    import keyring

    keyring.set_password(SERVICE, name, value)


_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


def get_db_key(create: bool) -> str:
    """DBの暗号鍵（32バイトを16進数で）。create=True のときだけ新しく作る。"""
    key = get_secret(DB_KEY)
    if key:
        if not _HEX64.match(key):
            raise ValueError("DBの鍵の形式が不正です（16進数64文字である必要があります）")
        return key
    if not create:
        raise RuntimeError(
            "DBの鍵が見つかりません。鍵を失うとDBは読めません。"
            "控えてある鍵を `meetminutes secrets set db-key` で登録してください。"
        )
    key = secrets.token_hex(32)
    set_secret(DB_KEY, key)
    return key
