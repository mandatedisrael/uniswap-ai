#!/usr/bin/env python3
"""
PreToolUse guard for the bidder skill: the agent may write only to its own local fork.

Claude Code runs this before every Bash command while the bidder skill is active
(see the hooks block in SKILL.md). It reads the hook's JSON on stdin and exits 2,
with the reason on stderr, to block a command. Exit 0 lets the normal permission
flow continue.

Blocked:
  - cast send, mktx, rpc and publish unless --rpc-url is literally the skill's fork
    (http://127.0.0.1:28545); the hook sees the command before the shell expands
    it, so a variable such as "$FORK" cannot be checked and is refused;
  - cast send without --unlocked, so no key or keystore (including one named by
    ETH_KEYSTORE_ACCOUNT in the environment) can ever sign;
  - cast publish anywhere, and every signing cast wallet subcommand;
  - any wallet or key flag (--private-key, --mnemonic, --account, --keystore,
    --ledger, --trezor, ...), in any command;
  - eth_sendRawTransaction and eth_sendTransaction in any command;
  - a command that mentions cast but cannot be parsed.

Agents without hook support follow the same rules from SKILL.md's prose.
"""

import json
import re
import shlex
import sys

FORK_URLS = {"http://127.0.0.1:28545", "http://localhost:28545"}
WRITE_SUBCOMMANDS = {"send", "s", "mktx", "m", "rpc", "rp", "publish", "p"}
WALLET_SIGNING = {"sign", "s", "sign-auth", "sa", "new", "n", "new-mnemonic", "nm", "import", "i",
                  "private-key", "pk", "decrypt-keystore", "dk", "change-password", "cp"}
SECRET_FLAGS = ("--private-key", "--private-keys", "--mnemonic", "--mnemonic-passphrase", "--mnemonic-index",
                "--mnemonic-derivation-path", "--account", "--keystore", "--password", "--password-file",
                "--ledger", "--trezor", "--aws", "--gcp", "--turnkey", "--interactive", "--hd-path")
SEND_METHODS = re.compile(r"eth_send(Raw)?Transaction", re.IGNORECASE)
OPERATORS = {";", "&&", "||", "|", "&", "\n", "(", ")", "|&", ";;"}
MAX_DEPTH = 4


def _is_cast(token: str) -> bool:
    token = token.lstrip("`'\"")
    return token == "cast" or token.endswith("/cast")


def _segments(tokens):
    """Split a token list at shell operators."""
    current = []
    for token in tokens:
        if token in OPERATORS or set(token) <= set(";&|()"):
            if current:
                yield current
            current = []
        else:
            current.append(token)
    if current:
        yield current


def _flag_value(args, flag):
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(flag + "="):
            return arg[len(flag) + 1:]
    return None


def _check_cast(args):
    """args are the tokens after 'cast'. Returns a reason to block, or None."""
    words = [a for a in args if not a.startswith("-")]
    if not words:
        return None
    sub = words[0]
    if sub == "wallet":
        if len(words) > 1 and words[1] in WALLET_SIGNING:
            return f"cast wallet {words[1]} handles keys; the bidder skill never does. The user signs in their own wallet."
        return None
    if sub not in WRITE_SUBCOMMANDS:
        return None
    if sub in ("publish", "p"):
        return "cast publish broadcasts a signed transaction; the bidder skill never broadcasts."
    url = _flag_value(args, "--rpc-url") or _flag_value(args, "-r")
    if url not in FORK_URLS:
        return (f"cast {sub} may only target the skill's local fork, written literally as "
                "--rpc-url http://127.0.0.1:28545 (variables cannot be checked before the shell expands them). "
                "Real-network transactions are signed and sent by the user.")
    if sub in ("send", "s") and "--unlocked" not in args:
        return "cast send on the fork must use --unlocked with the placeholder sender, so no key is ever used."
    return None


def check(command: str, depth: int = 0):
    """Return a reason to block the command, or None to allow it."""
    if not isinstance(command, str):
        return None
    if SEND_METHODS.search(command):
        return "Sending transactions over RPC is not allowed in the bidder skill; the user signs and sends."
    for flag in SECRET_FLAGS:
        if re.search(rf"(^|[\s'\"=]){re.escape(flag)}(?=$|[\s=])", command):
            return f"{flag} is a wallet or key flag; the bidder skill never handles keys."
    if "cast" not in command:
        return None
    if depth > MAX_DEPTH:
        return "Command nesting is too deep to check."
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return "This command mentions cast but cannot be parsed, so it cannot be checked."
    for segment in _segments(tokens):
        for i, token in enumerate(segment):
            if _is_cast(token):
                reason = _check_cast(segment[i + 1:])
                if reason:
                    return reason
            elif "cast" in token and any(c.isspace() for c in token):
                # A quoted script, as in: bash -c "cast send ...".
                reason = check(token, depth + 1)
                if reason:
                    return reason
    return None


def main():
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    if event.get("tool_name") != "Bash":
        return 0
    reason = check((event.get("tool_input") or {}).get("command"))
    if reason:
        print(f"Blocked by the bidder skill's guard: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
