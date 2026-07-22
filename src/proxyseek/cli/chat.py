"""Interactive terminal chat client.

Replaces old/chat_cli.py, which was a bare top-level script: it read
dsk/cookies.json directly to extract userToken, then dropped straight into
a while-True REPL with no error handling around a missing cookies file, a
missing userToken, or a network error mid-conversation - any of those would
crash with a raw traceback.

Behavior is otherwise identical: same prompt style ("> "), same /exit
command, same streaming text output, same parent_message_id threading via
the 'meta' chunk type. The only functional additions are a friendlier error
message when cookies.json/userToken is missing, and Ctrl+C no longer prints
a traceback.
"""

import sys

from proxyseek.accounts import AccountPool
from proxyseek.config import get_settings
from proxyseek.exceptions import AuthenticationError


def _load_account_pool() -> AccountPool:
    try:
        return AccountPool.from_settings(get_settings())
    except AuthenticationError as error:
        print(
            f"error: {error}\n"
            "Run `python -m proxyseek.cloudflare.cookie_refresher --manual "
            "--account <label>` to log in to an authorized account.",
            file=sys.stderr,
        )
        raise SystemExit(1) from error


def main() -> None:
    api = _load_account_pool()
    chat_id = api.create_chat_session()
    parent_id = None

    print(f"Chat started with {api.account_count} authorized account(s). Type /exit to quit.\n")

    try:
        while True:
            try:
                prompt = input("> ")
            except EOFError:
                break

            if prompt.strip() == "/exit":
                break
            if not prompt.strip():
                continue

            for chunk in api.chat_completion(chat_id, prompt, parent_message_id=parent_id):
                if chunk["type"] == "text":
                    print(chunk["content"], end="", flush=True)
                elif chunk["type"] == "meta":
                    parent_id = chunk.get("parent_message_id")
            print("\n")
    except KeyboardInterrupt:
        print("\n\n⚠️ Operation cancelled by user")
        sys.exit(0)


if __name__ == "__main__":
    main()
