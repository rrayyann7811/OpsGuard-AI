"""Re-encrypt saved channel credentials with the current notification key."""

import argparse
import getpass

from cryptography.fernet import InvalidToken
from sqlalchemy import select

from app.accounts import audit
from app.config import get_settings
from app.database import SessionLocal, lock_write
from app.models import Channel
from app.notify import cipher


def rotate(factory, config, actor):
    keys = cipher(config)
    with factory.begin() as db:
        lock_write(db)
        channels = db.scalars(select(Channel).order_by(Channel.id)).all()
        for channel in channels:
            channel.credentials = keys.rotate(channel.credentials.encode()).decode()
            audit(db, actor, "channel.rotate-key", str(channel.id))
        return len(channels)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["rotate-key"])
    parser.parse_args()
    try:
        count = rotate(SessionLocal, get_settings(), "cli:" + getpass.getuser())
    except (InvalidToken, ValueError):
        parser.error("Check current and previous keys. No channels were changed.")
    print(f"Rotated credentials for {count} channels.")


if __name__ == "__main__":
    main()
