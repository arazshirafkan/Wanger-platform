"""`wanger-platform <command>`"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import signal
from pathlib import Path

MIGRATIONS = Path(__file__).parent / "migrations"


def _newer_database(head: str, known: set[str]) -> tuple[str, str] | None:
    """(version, oldest compatible release) of a database that a newer release has already migrated."""
    import psycopg

    from wanger_platform.core.config import get_settings

    with psycopg.connect(
        get_settings().database_url.get_secret_value(), prepare_threshold=None
    ) as connection:
        if connection.execute("SELECT to_regclass('core.schema_state')").fetchone() == (None,):
            return None
        row = connection.execute(
            "SELECT version_num, (SELECT oldest_compatible FROM core.schema_state) FROM core.alembic_version"
        ).fetchone()
    return None if row is None or row[0] in known else (row[0], row[1] or head)


def migrate(revision: str = "head") -> None:
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    if revision == "head":
        scripts = ScriptDirectory.from_config(config)
        head = scripts.get_current_head() or ""
        newer = _newer_database(head, {s.revision for s in scripts.walk_revisions()})
        if newer is not None:
            # A rollback: this release is older than the database. Going on is safe as long as nothing it needs was
            # removed, and stopping here would turn every rollback into an outage.
            version, oldest = newer
            if head < oldest:
                raise SystemExit(
                    f"the database is at {version} and needs a release with migration {oldest} or later"
                )
            print(
                f"the database ({version}) is newer than this release ({head}); it is compatible, nothing to do"
            )
            return
    (command.upgrade if revision == "head" else command.downgrade)(config, revision)


async def _seed() -> None:
    from wanger_platform.core.db import dispose, session_scope
    from wanger_platform.seed import seed

    async with session_scope() as session:
        await seed(session)
    await dispose()


async def _reset_second_factor(email: str) -> None:
    from sqlalchemy import select

    from wanger_platform.core.db import dispose, session_scope
    from wanger_platform.core.principal import audit
    from wanger_platform.modules.identity import service
    from wanger_platform.modules.identity.models import User

    async with session_scope() as session:
        person = await session.scalar(select(User).where(User.email == email.lower()))
        if person is None:
            raise SystemExit("no account has this address")
        await service.reset_second_factor(session, person)
        audit(session, None, None, "second_factor.reset", "user", person.id, note="from the command line")
        await session.commit()
    await dispose()


async def _worker() -> None:
    from wanger_platform import main
    from wanger_platform.core import jobs, logging
    from wanger_platform.core.config import get_settings
    from wanger_platform.core.db import dispose

    logging.configure(get_settings().log_level)
    stop = asyncio.Event()

    def end() -> None:
        stop.set()
        jobs.wake()

    for name in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(name, end)
    await main.run_worker(stop)
    await dispose()


def openapi() -> str:
    from wanger_platform.main import create_app

    return json.dumps(create_app().openapi(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def generate_secrets() -> str:
    """Fresh values for a new installation, in the format of an env file. Keep the output out of repositories."""
    from wanger_platform.core.tokens import generate_private_key
    from wanger_platform.modules.notifications.webpush import generate_keys

    def line(value: str) -> str:
        return '"' + value.strip().replace("\n", "\\n") + '"'

    private, public = generate_keys()
    return "\n".join(
        [
            f"WP_SECRET_KEY={secrets.token_urlsafe(48)}",
            f"WP_JWT_PRIVATE_KEY={line(generate_private_key())}",
            f"WP_TICK_SECRET={secrets.token_urlsafe(32)}",
            f"WP_VAPID_PRIVATE_KEY={line(private)}",
            f"WP_VAPID_PUBLIC_KEY={public}",
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="wanger-platform")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="run the API (and the worker, unless WP_EMBEDDED_WORKER=false)")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true")
    commands.add_parser("worker", help="run only the background worker")
    commands.add_parser("migrate", help="bring the database to the newest version")
    down = commands.add_parser("downgrade", help="go back to an older version (destroys newer data)")
    down.add_argument("revision")
    commands.add_parser("seed", help="insert the starting data")
    commands.add_parser("generate-secrets", help="print new secrets for an installation")
    reset = commands.add_parser("reset-second-factor", help="for an owner who lost the phone and the codes")
    reset.add_argument("email")
    commands.add_parser("openapi", help="print the API contract")
    args = parser.parse_args()

    if args.command == "serve":
        import uvicorn

        uvicorn.run(
            "wanger_platform.main:create_app",
            factory=True,
            host=args.host,
            port=args.port,
            reload=args.reload,
            access_log=False,
            server_header=False,
            proxy_headers=False,  # core/http.py decides which forwarded addresses count
            timeout_graceful_shutdown=25,
        )
    elif args.command == "worker":
        asyncio.run(_worker())
    elif args.command == "migrate":
        migrate()
    elif args.command == "downgrade":
        migrate(args.revision)
    elif args.command == "seed":
        asyncio.run(_seed())
    elif args.command == "reset-second-factor":
        asyncio.run(_reset_second_factor(args.email))
    elif args.command == "generate-secrets":
        print(generate_secrets())
    else:
        print(openapi(), end="")
