import argparse
import getpass
from pydantic import ValidationError
from fastapi import HTTPException
from app.accounts import NewUser, create_user, ROLES
from app.database import initialize_database, engine, SessionLocal


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["create"])
    parser.add_argument("email")
    parser.add_argument("--role", choices=ROLES, required=True)
    args = parser.parse_args()
    password = getpass.getpass("Password (12–256 characters): ")
    if password != getpass.getpass("Confirm password: "):
        parser.error("Passwords differ")
    try:
        body = NewUser(email=args.email, password=password, role=args.role)
        initialize_database(engine)
        with SessionLocal.begin() as db:
            create_user(db, body, "cli:" + getpass.getuser())
    except ValidationError:
        parser.error("Invalid email or password length")
    except HTTPException as exc:
        parser.error(exc.detail)
    print("Created", body.email, body.role)


if __name__ == "__main__":
    main()
