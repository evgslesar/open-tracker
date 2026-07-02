from __future__ import annotations

import typer
import uvicorn

from opentracker.bootstrap import init_engine
from opentracker.db import transaction

app = typer.Typer(help="Open Tracker - affiliate/CPA traffic tracker")


@app.command("init-db")
def init_db() -> None:
    """Create database tables and the default admin user."""
    init_engine()
    typer.echo("Database initialized")
    typer.echo("Login: admin@example.local  Password: admin")


@app.command("upgrade-db")
def upgrade_db() -> None:
    """Apply lightweight schema upgrades to an existing database."""
    from opentracker.config import get_settings
    from opentracker.core.schema import build_metadata, sync_schema_columns
    from opentracker.db import create_db_engine

    engine = create_db_engine(get_settings().database_url)
    metadata = build_metadata()
    sync_schema_columns(engine, metadata)
    typer.echo("Database schema upgraded")


@app.command("seed-demo")
def seed_demo() -> None:
    """Seed demo campaigns, streams, offers, clicks and conversions."""
    from opentracker.core.demo import seed_demo_data

    engine, _ = init_engine()
    with transaction(engine) as conn:
        seed_demo_data(conn)
    typer.echo("Demo data seeded")
    typer.echo("Login: admin@example.local  Password: admin")


@app.command("set-password")
def set_password(email: str, password: str) -> None:
    """Set a user's password."""
    from opentracker.core.security import set_user_password

    engine, _ = init_engine()
    with transaction(engine) as conn:
        set_user_password(conn, email, password)
    typer.echo(f"Password updated for {email}")


@app.command("make-token")
def make_token(email: str) -> None:
    """Generate (or rotate) the API token for a user. Prints the token."""
    from opentracker.core.security import generate_api_token

    engine, _ = init_engine()
    with transaction(engine) as conn:
        from sqlalchemy import select

        users = conn.engine._opentracker_metadata.tables["sys_users"]
        uid = conn.execute(
            select(users.c.id).where(users.c.email == email).limit(1)
        ).first()
        if uid is None:
            typer.echo(f"User not found: {email}")
            raise typer.Exit(1)
        token = generate_api_token(conn, uid._mapping["id"])
    typer.echo(token)


@app.command("download-geoip")
def download_geoip(
    license_key: str = typer.Option("", help="MaxMind license key (free at maxmind.com)"),
) -> None:
    """Download GeoLite2 databases into the geoip/ directory.

    Without a license key the command prints instructions. GeoLite2 is free but
    requires a MaxMind account.
    """
    from pathlib import Path

    from opentracker.config import get_settings

    geoip_dir = Path(get_settings().geoip_dir)
    geoip_dir.mkdir(parents=True, exist_ok=True)
    if not license_key:
        typer.echo(
            "GeoLite2 requires a (free) MaxMind license key.\n"
            "1. Sign up at https://www.maxmind.com/en/geolite2/signup\n"
            "2. opentracker download-geoip --license-key YOUR_KEY\n"
            f"Databases will be saved to: {geoip_dir}\n"
            "Expected files: GeoLite2-City.mmdb, GeoLite2-ASN.mmdb"
        )
        return
    typer.echo("Automatic download is not yet implemented; please download manually:")
    typer.echo(f"  Place GeoLite2-City.mmdb and GeoLite2-ASN.mmdb in {geoip_dir}")


@app.command("compile-translations")
def compile_translations() -> None:
    """Compile gettext .po files into .mo catalogs."""
    from opentracker.i18n import compile_translation_catalogs

    count = compile_translation_catalogs()
    if count == 0:
        from pathlib import Path

        from opentracker.config import get_settings

        typer.echo(f"No locales directory at {Path(get_settings().locales_dir)}")
        raise typer.Exit(1)
    typer.echo(f"Done ({count} catalog(s)).")


@app.command("check-health")
def check_health() -> None:
    """Check health of offers, landings, and streams; apply configured actions."""
    from opentracker.core.health_monitor import check_all_health, health_summary

    engine, _ = init_engine()
    with transaction(engine) as conn:
        results = check_all_health(conn)
        summary = health_summary(results)
    typer.echo(f"Checked {summary['total']}: {summary['ok']} OK, {summary['failed']} failed")
    for item in summary["results"]:
        if not item["ok"]:
            action = f" → {item['action_taken']}" if item.get("action_taken") else ""
            typer.echo(
                f"  FAIL {item['entity_type']}#{item['entity_id']}: "
                f"{item['detail']}{action}"
            )


@app.command("run")
def run(host: str = "127.0.0.1", port: int = 8080, reload: bool = False) -> None:
    """Run the development server."""
    uvicorn.run(
        "opentracker.web.app:create_app",
        host=host,
        port=port,
        factory=True,
        reload=reload,
    )


if __name__ == "__main__":
    app()
