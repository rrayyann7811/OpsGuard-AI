"""Manage local accounts from the deployment host."""

import argparse
import getpass
import sys

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete

from app.accounts import ROLES, NewUser, audit, clear_delays, create_user, hasher
from app.database import initialize_database, engine, lock_write, SessionLocal
from app.models import LoginSession, User


def recover(db, email, actor, password_hash=None):
    lock_write(db)
    user = db.get(User, email)
    if user is None:
        raise HTTPException(404, "Unknown account")
    clear_delays(db, email)
    if password_hash is not None:
        user.password_hash = password_hash
        db.execute(delete(LoginSession).where(LoginSession.email == email))
        audit(db, actor, "user.reset-password", email)
    else:
        audit(db, actor, "user.unlock", email)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("email")
    create.add_argument("--role", choices=ROLES, required=True)
    reset = commands.add_parser("reset-password")
    reset.add_argument("email")
    commands.add_parser("unlock").add_argument("email")
    for command in (create, reset):
        command.add_argument(
            "--password-stdin",
            action="store_true",
            help="Read one password line from non-terminal stdin without confirmation",
        )
    args = parser.parse_args()
    email = args.email.strip().lower()
    actor = "cli:" + getpass.getuser()
    password_hash = None
    try:
        if args.command != "unlock":
            if args.password_stdin:
                if sys.stdin.isatty():
                    parser.error("--password-stdin requires non-terminal input")
                password = sys.stdin.readline(259).removesuffix("\n").removesuffix("\r")
            else:
                password = getpass.getpass("Password (12–256 characters): ")
                if password != getpass.getpass("Confirm password: "):
                    parser.error("Passwords differ")
            if not 12 <= len(password) <= 256:
                parser.error("Password must contain 12–256 characters")
            if args.command == "reset-password":
                password_hash = hasher.hash(password)
        initialize_database(engine)
        with SessionLocal.begin() as db:
            if args.command == "create":
                create_user(
                    db, NewUser(email=email, password=password, role=args.role), actor
                )
            else:
                recover(db, email, actor, password_hash)
    except ValidationError:
        parser.error("Invalid email or password length")
    except HTTPException as exc:
        parser.error(exc.detail)
    print(args.command, "completed for", email)


if __name__ == "__main__":
    main()
