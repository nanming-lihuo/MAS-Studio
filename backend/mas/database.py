"""MySQL administration stays server-side; generated code receives one isolated schema account."""

import re
import secrets
from dotenv import dotenv_values
import pymysql
from .config import DEMO, DomainError
from .security import protect, reveal


def initialize(store):
    try:
        store.get("database_settings")
        return
    except DomainError:
        pass
    env = dotenv_values(DEMO / ".env")
    password = env.get("MYSQL_PASSWORD", "")
    store.create(
        "database_settings",
        {
            "host": env.get("MYSQL_HOST", "127.0.0.1"),
            "port": int(env.get("MYSQL_PORT") or 3306),
            "user": env.get("MYSQL_USER", "root"),
            "secret": protect(password) if password else "",
            "enabled": bool(password),
        },
        id="database_settings",
    )


def public_settings(record):
    return {
        **record,
        "data": {
            **{k: v for k, v in record["data"].items() if k != "secret"},
            "has_password": bool(record["data"].get("secret")),
        },
    }


def save(store, body):
    old = store.get("database_settings")
    data = body.get("data", {})
    host = str(data.get("host", "127.0.0.1"))
    port = int(data.get("port", 3306))
    user = str(data.get("user", "root"))
    if host not in {"127.0.0.1", "localhost", "::1"} or not 1 <= port <= 65535:
        raise DomainError("第一版仅连接本机 MySQL，端口需有效")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", user):
        raise DomainError("数据库用户名无效")
    fields = {
        "host": host,
        "port": port,
        "user": user,
        "enabled": bool(data.get("enabled")),
        "secret": (
            protect(data["password"])
            if data.get("password")
            else old["data"].get("secret", "")
        ),
    }
    return public_settings(
        store.update(old["id"], fields, body.get("version", old["version"]))
    )


def connect(settings):
    return pymysql.connect(
        host=settings["host"],
        port=settings["port"],
        user=settings["user"],
        password=reveal(settings.get("secret", "")),
        connect_timeout=5,
        read_timeout=10,
        write_timeout=10,
        charset="utf8mb4",
        autocommit=True,
    )


def test(store):
    try:
        with connect(store.get("database_settings")["data"]) as conn:
            with conn.cursor() as c:
                c.execute("SELECT VERSION()")
                version = c.fetchone()[0]
        return {"ok": True, "version": version}
    except pymysql.MySQLError as e:
        raise DomainError(
            "MySQL 连接失败，错误码 " + str(e.args[0]) + "。请检查服务、用户和密码。"
        ) from None


def prepare(store, project_id, run_id, *, draft=False):
    id = ("db_draft_" if draft else "db_") + run_id
    try:
        existing = store.get(id, "database_binding")
        if existing["data"].get("status") == "ready":
            return existing
    except DomainError:
        existing = None
    config = store.get("database_settings")["data"]
    if not config.get("enabled"):
        raise DomainError("缺少已启用的 MySQL 连接配置")
    prefix = "mas_draft_" if draft else "mas_"
    schema = prefix + project_id + "_" + run_id[:8]
    user = prefix + run_id
    if not existing:
        existing = store.create(
            "database_binding",
            {
                "host": config["host"],
                "port": config["port"],
                "schema": schema,
                "user": user,
                "secret": protect(secrets.token_urlsafe(28)),
                "status": "provisioning",
            },
            project_id=project_id,
            parent_id=run_id,
            id=id,
        )
    password = reveal(existing["data"]["secret"])
    try:
        with connect(config) as conn:
            with conn.cursor() as c:
                c.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{schema}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
                c.execute(
                    "CREATE USER IF NOT EXISTS %s@'localhost' IDENTIFIED BY %s",
                    (user, password),
                )
                c.execute(
                    f"GRANT ALL PRIVILEGES ON `{schema}`.* TO %s@'localhost'", (user,)
                )
        return store.patch(id, {"status": "ready"})
    except pymysql.MySQLError as e:
        raise DomainError(
            "MySQL 隔离库/专用账号创建失败，错误码 "
            + str(e.args[0])
            + "。管理账号需要建库和授权权限。"
        ) from None


def environment(store, run_id, *, draft=False):
    try:
        d = store.get(("db_draft_" if draft else "db_") + run_id, "database_binding")[
            "data"
        ]
    except DomainError:
        return {}
    return {
        "MYSQL_HOST": d["host"],
        "MYSQL_PORT": str(d["port"]),
        "MYSQL_DATABASE": d["schema"],
        "MYSQL_USER": d["user"],
        "MYSQL_PASSWORD": reveal(d["secret"]),
    }
