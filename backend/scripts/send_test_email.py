"""Founder CLI for a single Cloudflare send through the durable outbox."""

import argparse
import uuid

from sqlalchemy.orm import Session

from core.db import make_engine
from core.email_client import send_email


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--to", required=True)
    parser.add_argument("--provider", choices=("cloudflare",), required=True)
    parser.add_argument("--send", action="store_true")
    args = parser.parse_args()
    local, separator, domain = args.to.partition("@")
    if (
        not (local and separator and domain)
        or "@" in domain
        or any(character.isspace() or character in "<>,;\0" for character in args.to)
    ):
        parser.error("--to requires one email address")
    if not args.send:
        print("Dry run. With --send, submit one Cloudflare test email through the outbox.")
        return
    try:
        with Session(make_engine()) as session:
            accepted = send_email(
                args.to,
                "Aspirova email delivery test",
                "<p>This is a test of Aspirova email delivery.</p>",
                "This is a test of Aspirova email delivery.",
                session=session,
                kind="delivery_test",
                identity=uuid.uuid4(),
            )
    except Exception:
        raise SystemExit("Email test failed. Check delivery health before trying again.") from None
    if not accepted:
        raise SystemExit("Email acceptance unconfirmed. Check delivery health before trying again.")
    print("Cloudflare accepted one test email. Check delivery health for its delivery event.")


if __name__ == "__main__":
    main()
