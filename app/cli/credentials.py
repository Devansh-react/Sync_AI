"""Administrative CLI for company provisioning and credential lifecycle.

Examples:
    python -m app.cli.credentials provision --name "Acme Manufacturing" --slug acme-manufacturing
    python -m app.cli.credentials rotate --identity-id <uuid> --mode grace
    python -m app.cli.credentials revoke --credential-id <uuid>
    python -m app.cli.credentials inspect --company-slug acme-manufacturing
    python -m app.cli.credentials list-credentials --identity-id <uuid>
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.db.session import dispose_engine, get_session_factory
from app.services import company_provisioning
from app.services.company_provisioning import (
    CompanyInspection,
    CompanyProvisioningInput,
    ProvisioningError,
)
from app.services.credential_service import (
    CredentialError,
    CredentialMetadata,
    CredentialRotationResult,
    IssuedCredential,
    list_credentials,
    revoke_credential,
    rotate_credential,
)


def _parse_uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid UUID: {value!r}") from exc


def _parse_datetime(value: str) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid ISO-8601 datetime: {value!r}"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError(
            "Datetime must include a UTC offset or trailing Z."
        )
    return parsed.astimezone(timezone.utc)


def _format_datetime(value: datetime | None) -> str:
    if value is None:
        return "never"
    return value.astimezone(timezone.utc).isoformat()


def _format_role(value: str | None) -> str:
    return value if value is not None else "none"


def _print_issued_key(issued: IssuedCredential) -> None:
    print(
        "  credential_id="
        f"{issued.credential_id} | key_id={issued.key_id} | "
        f"expires_at={_format_datetime(issued.expires_at)} | "
        f"api_key={issued.api_key}"
    )


def _print_credential_metadata(
    metadata: CredentialMetadata,
    *,
    indent: str = "  ",
) -> None:
    print(
        f"{indent}credential_id={metadata.credential_id} | "
        f"key_id={metadata.key_id} | "
        f"created_at={_format_datetime(metadata.created_at)} | "
        f"expires_at={_format_datetime(metadata.expires_at)} | "
        f"revoked_at={_format_datetime(metadata.revoked_at)} | "
        f"last_used_at={_format_datetime(metadata.last_used_at)}"
    )


def _print_inspection(inspection: CompanyInspection) -> None:
    print("Company")
    print(f"  company_id={inspection.company_id}")
    print(f"  company_name={inspection.company_name}")
    print(f"  company_slug={inspection.company_slug}")
    print(f"  created_at={_format_datetime(inspection.created_at)}")
    for identity in inspection.identities:
        print(
            f"  identity_id={identity.identity_id} | "
            f"identity_name={identity.identity_name} | "
            f"identity_type={identity.identity_type} | "
            f"role={_format_role(identity.role)} | "
            f"is_active={str(identity.is_active).lower()}"
        )
        if not identity.credentials:
            print("    credentials: none")
        for credential in identity.credentials:
            _print_credential_metadata(credential, indent="    ")


def _command_provision(
    args: argparse.Namespace,
    *,
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> int:
    hmac_secret = settings.require_credential_hmac_secret()
    result = company_provisioning.provision_company(
        session_factory,
        CompanyProvisioningInput(
            name=args.name,
            slug=args.slug,
            feed_identity_name=args.feed_identity_name,
            operations_identity_name=args.operations_identity_name,
            finance_identity_name=args.finance_identity_name,
            credential_expires_at=args.expires_at,
            non_expiring=args.non_expiring,
        ),
        hmac_secret,
        settings,
    )
    print("Company provisioned.")
    print(f"  company_id={result.company_id}")
    print(f"  company_name={result.company_name}")
    print(f"  company_slug={result.company_slug}")
    print(
        "SENSITIVE: The new API keys below are shown ONCE and cannot be recovered."
    )
    print("Store them securely. Never commit this output or write it to shared logs.")
    for identity in result.identities:
        print(
            f"  identity_id={identity.identity_id} | "
            f"identity_name={identity.identity_name} | "
            f"identity_type={identity.identity_type} | "
            f"role={_format_role(identity.role)}"
        )
        _print_issued_key(identity.credential)
    return 0


def _command_rotate(
    args: argparse.Namespace,
    *,
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> int:
    hmac_secret = settings.require_credential_hmac_secret()
    grace_period = (
        timedelta(minutes=args.grace_minutes)
        if args.mode == "grace" and args.grace_minutes is not None
        else None
    )
    result: CredentialRotationResult = rotate_credential(
        session_factory,
        identity_id=args.identity_id,
        hmac_secret=hmac_secret,
        settings=settings,
        mode=args.mode,
        grace_period=grace_period,
        expires_at=args.expires_at,
        non_expiring=args.non_expiring,
    )
    print(f"Credential rotated (mode={result.mode.value}).")
    print("Previous credential:")
    _print_credential_metadata(result.previous)
    if result.mode.value == "grace":
        print(
            "  The previous credential remains usable only until its "
            "expires_at above."
        )
    else:
        print(
            "  Manual mode left the previous credential active; revoke it "
            "explicitly when ready."
        )
    print(
        "SENSITIVE: The new API key below is shown ONCE and cannot be recovered."
    )
    print("Store it securely. Never commit this output or write it to shared logs.")
    print("New credential:")
    _print_issued_key(result.new_credential)
    return 0


def _command_revoke(
    args: argparse.Namespace,
    *,
    session_factory: sessionmaker[Session],
) -> int:
    metadata = revoke_credential(
        session_factory,
        credential_id=args.credential_id,
    )
    print("Credential revoked.")
    _print_credential_metadata(metadata)
    return 0


def _command_inspect(
    args: argparse.Namespace,
    *,
    session_factory: sessionmaker[Session],
) -> int:
    inspection = company_provisioning.inspect_company(
        session_factory,
        company_slug=args.company_slug,
        company_id=args.company_id,
    )
    _print_inspection(inspection)
    return 0


def _command_list_credentials(
    args: argparse.Namespace,
    *,
    session_factory: sessionmaker[Session],
) -> int:
    with session_factory() as session:
        credentials = list_credentials(session, args.identity_id)
    print(f"Credentials for identity {args.identity_id}:")
    if not credentials:
        print("  none")
    for credential in credentials:
        _print_credential_metadata(credential)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.credentials",
        description="Synq AI administrative provisioning and credential CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    provision = subparsers.add_parser(
        "provision", help="Provision a company and three initial credentials."
    )
    provision.add_argument("--name", required=True, help="Company display name.")
    provision.add_argument("--slug", required=True, help="Unique company slug.")
    provision.add_argument("--feed-identity-name", default=None)
    provision.add_argument("--operations-identity-name", default=None)
    provision.add_argument("--finance-identity-name", default=None)
    provision_expiry = provision.add_mutually_exclusive_group()
    provision_expiry.add_argument(
        "--expires-at",
        type=_parse_datetime,
        default=None,
        help="Timezone-aware ISO-8601 credential expiration.",
    )
    provision_expiry.add_argument(
        "--non-expiring",
        action="store_true",
        help="Request non-expiring credentials (requires server opt-in).",
    )

    rotate = subparsers.add_parser(
        "rotate", help="Rotate an identity's latest active credential."
    )
    rotate.add_argument("--identity-id", type=_parse_uuid, required=True)
    rotate.add_argument(
        "--mode",
        choices=("grace", "manual"),
        default="grace",
        help="grace: cap old key expiration (default 15m); manual: keep old key active.",
    )
    rotate.add_argument(
        "--grace-minutes",
        type=int,
        default=None,
        help="Override the configured default grace period (15 minutes).",
    )
    rotate_expiry = rotate.add_mutually_exclusive_group()
    rotate_expiry.add_argument(
        "--expires-at",
        type=_parse_datetime,
        default=None,
        help="Timezone-aware ISO-8601 expiration for the new credential.",
    )
    rotate_expiry.add_argument(
        "--non-expiring",
        action="store_true",
        help="Request a non-expiring new credential (requires server opt-in).",
    )

    revoke = subparsers.add_parser("revoke", help="Revoke a credential immediately.")
    revoke.add_argument("--credential-id", type=_parse_uuid, required=True)

    inspect = subparsers.add_parser(
        "inspect", help="Show company, identities, and credential metadata."
    )
    inspect_target = inspect.add_mutually_exclusive_group(required=True)
    inspect_target.add_argument("--company-slug", default=None)
    inspect_target.add_argument("--company-id", type=_parse_uuid, default=None)

    listing = subparsers.add_parser(
        "list-credentials", help="List credential metadata for an identity."
    )
    listing.add_argument("--identity-id", type=_parse_uuid, required=True)
    return parser


def main(
    argv: list[str] | None = None,
    *,
    session_factory: sessionmaker[Session] | None = None,
    settings: Settings | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    effective_settings = settings if settings is not None else get_settings()
    owns_engine = session_factory is None
    effective_factory = (
        session_factory if session_factory is not None else get_session_factory()
    )
    try:
        if args.command == "provision":
            return _command_provision(
                args,
                session_factory=effective_factory,
                settings=effective_settings,
            )
        if args.command == "rotate":
            return _command_rotate(
                args,
                session_factory=effective_factory,
                settings=effective_settings,
            )
        if args.command == "revoke":
            return _command_revoke(
                args,
                session_factory=effective_factory,
            )
        if args.command == "inspect":
            return _command_inspect(
                args,
                session_factory=effective_factory,
            )
        if args.command == "list-credentials":
            return _command_list_credentials(
                args,
                session_factory=effective_factory,
            )
        raise AssertionError(f"Unhandled command: {args.command}")
    except (ProvisioningError, CredentialError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        print(
            f"ERROR: Database operation failed ({type(exc).__name__}).",
            file=sys.stderr,
        )
        return 1
    finally:
        if owns_engine:
            dispose_engine()


if __name__ == "__main__":
    raise SystemExit(main())
