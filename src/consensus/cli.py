"""`consensus` CLI (planner-owned): migrate, bootstrap, create-user."""

from __future__ import annotations

import argparse
import getpass
import sys


def _bootstrap() -> None:
    from consensus.core import graphdb, storage, vector
    from consensus.core.config import get_settings
    from consensus.core.db.migrate import apply_all

    print("migrations applied:", apply_all(get_settings().mysql_owner_url))
    storage.ensure_buckets()
    print("minio buckets ok")
    vector.ensure_collections()
    print("milvus collections ok")
    graphdb.ensure_constraints()
    print("neo4j constraints ok")


def _create_user(username: str, role: str, display_name: str | None) -> None:
    from sqlalchemy import text

    from consensus.core.auth import hash_password
    from consensus.core.db import session_scope

    pw = getpass.getpass(f"password for {username}: ")
    if len(pw) < 8 or pw != getpass.getpass("repeat: "):
        sys.exit("passwords must match and be >= 8 characters")
    with session_scope() as s:
        s.execute(
            text("INSERT INTO users (username, display_name, password_hash, role) VALUES (:u, :d, :p, :r)"),
            {"u": username.lower(), "d": display_name or username, "p": hash_password(pw), "r": role},
        )
    print(f"created {role} {username.lower()}")


def main() -> None:
    p = argparse.ArgumentParser(prog="consensus")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    sub.add_parser("bootstrap")
    cu = sub.add_parser("create-user")
    cu.add_argument("username")
    cu.add_argument("--role", choices=["analyst", "pm", "admin"], default="admin")
    cu.add_argument("--display-name")
    a = p.parse_args()
    if a.cmd == "migrate":
        from consensus.core.config import get_settings
        from consensus.core.db.migrate import apply_all

        print(apply_all(get_settings().mysql_owner_url))
    elif a.cmd == "bootstrap":
        _bootstrap()
    else:
        _create_user(a.username, a.role, a.display_name)


if __name__ == "__main__":
    main()
