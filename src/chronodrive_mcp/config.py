"""Where credentials and data come from. Environment variables only: nothing is read from or written to the repo.

  CHRONODRIVE_EMAIL              account e-mail
  CHRONODRIVE_PASSWORD           password, or
  CHRONODRIVE_PASSWORD_CMD       a command printing it (e.g. `op read "op://Vault/Chronodrive/password"`,
                                 `security find-generic-password -s chronodrive -w`, `pass chronodrive`)
  CHRONODRIVE_SITE_ID / _MODE    optional store override (default: the store the account last used)
  CHRONODRIVE_STATE_DIR          history database and session (default: ~/.local/state/chronodrive-mcp)
"""
import os
import shlex
import subprocess
from pathlib import Path

from chronodrive_mcp.client import AuthError, Client, Credentials, urllib_transport


def state_dir() -> Path:
    default = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "chronodrive-mcp"
    path = Path(os.environ.get("CHRONODRIVE_STATE_DIR", default))
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def credentials(env=os.environ, run=subprocess.run) -> Credentials:
    email = env.get("CHRONODRIVE_EMAIL", "").strip()
    password = env.get("CHRONODRIVE_PASSWORD")
    if not password and env.get("CHRONODRIVE_PASSWORD_CMD"):
        out = run(shlex.split(env["CHRONODRIVE_PASSWORD_CMD"]), capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise AuthError("Connexion à Chronodrive refusée : CHRONODRIVE_PASSWORD_CMD a échoué.")
        password = out.stdout.rstrip("\n")
    if not email or not password:
        raise AuthError("Connexion à Chronodrive refusée : réglez CHRONODRIVE_EMAIL et CHRONODRIVE_PASSWORD "
                        "(ou CHRONODRIVE_PASSWORD_CMD).")
    return Credentials(email, password)


def site(env=os.environ) -> tuple[str, str] | None:
    sid, mode = env.get("CHRONODRIVE_SITE_ID"), env.get("CHRONODRIVE_SITE_MODE")
    return (sid, mode) if sid and mode else None


def make_client() -> Client:
    return Client(urllib_transport, credentials, state_dir(), site=site())
