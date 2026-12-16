"""Start the server:  python -m app

On start it prints where your data lives. If the data is already set up and
you're at a terminal, it asks for the passphrase right there; otherwise (or
if you just press Enter) the server starts locked and you unlock it from the
web page, e.g. from your phone.
"""

import argparse
import getpass
import sys

import uvicorn

from . import crypto
from .config import get_settings


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m app")
    ap.add_argument("--no-prompt", action="store_true", help="start locked; unlock from the web page")
    args = ap.parse_args()

    s = get_settings()
    print(f"\n  AI Companion\n  Data folder : {s.data_dir.resolve()}")
    print(f"  Model API   : {s.llm_base_url}  (model: {s.llm_model}, context {s.context_size})")
    print(f"  Listening   : http://{s.host}:{s.port}\n")

    if not crypto.is_initialised():
        print("  First run: open the page above in a browser to choose your passphrase and admin login.\n")
    elif not args.no_prompt and sys.stdin.isatty():
        while not crypto.is_unlocked():
            pw = getpass.getpass("  Passphrase (Enter to unlock from the web page instead): ")
            if not pw:
                break
            try:
                crypto.unlock(pw)
                print("  Unlocked.\n")
            except crypto.WrongPassphrase:
                print("  Wrong passphrase.")
            finally:
                del pw

    uvicorn.run("app.main:app", host=s.host, port=s.port, log_level="info", proxy_headers=True, forwarded_allow_ips="127.0.0.1")


if __name__ == "__main__":
    main()
