"""Benutzer auf der Kommandozeile verwalten, z. B. wenn das Admin-Passwort vergessen wurde.

    python -m app.benutzer liste
    python -m app.benutzer passwort <name>     # setzt ein neues Passwort (wird abgefragt)
    python -m app.benutzer admin <name>        # legt einen Admin an oder macht den Benutzer zum Admin
"""

import getpass
import sys

from .auth import create_user, find_user, hash_password, set_role, validate_password
from .db import open_session
from .models import User


def _ask_password() -> str:
    while True:
        pw = getpass.getpass("Neues Passwort: ")
        error = validate_password(pw)
        if error:
            print(error)
        elif pw != getpass.getpass("Wiederholen: "):
            print("Die Passwörter stimmen nicht überein.")
        else:
            return pw


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in {"liste", "passwort", "admin"} or (argv[0] != "liste" and len(argv) != 2):
        print(__doc__)
        return 2
    with open_session() as session:
        if argv[0] == "liste":
            for user in session.query(User).order_by(User.key):
                shown = f" – {user.display_name}" if user.display_name else ""
                print(f"{user.username}{shown}{f'  ({user.role_label})' if user.role != 'benutzer' else ''}")
            return 0
        name = argv[1]
        user = find_user(session, name)
        if argv[0] == "passwort":
            if user is None:
                print(f"Benutzer „{name}“ nicht gefunden.")
                return 1
            user.password_hash = hash_password(_ask_password())
            session.commit()
            print("Passwort geändert.")
        elif user is None:
            create_user(session, name, _ask_password(), "admin")
            print(f"Admin „{name}“ angelegt.")
        else:
            set_role(user, "admin")
            session.commit()
            print(f"„{user.username}“ ist jetzt Admin.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
