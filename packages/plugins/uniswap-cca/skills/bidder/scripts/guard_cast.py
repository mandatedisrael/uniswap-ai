#!/usr/bin/env python3
"""
PreToolUse guard for the bidder skill: the agent may write only to its own local fork.

Claude Code runs this before every Bash command while the bidder skill is active
(see the hooks block in SKILL.md). It reads the hook's JSON on stdin and exits 2,
with the reason on stderr, to block a command. Exit 0 lets the normal permission
flow continue.

Blocked:
  - cast send, rpc and publish unless --rpc-url is literally the skill's fork
    (http://127.0.0.1:28545); the hook sees the command before the shell expands
    it, so a variable such as "$FORK" cannot be checked and is refused;
  - cast send without --unlocked, so no key or keystore can ever sign;
  - cast mktx and cast publish anywhere (mktx signs, and anvil keeps the forked
    chain id, so a transaction signed for the fork is valid on the real chain);
  - every signing cast wallet subcommand;
  - wallet or key flags: long forms (--private-key, --mnemonic, --account,
    --keystore, --ledger, --trezor, ...) in any command, short forms (-l, -i, -t)
    in cast commands;
  - assignments to ETH_KEYSTORE*, ETH_PASSWORD, ETH_PRIVATE_KEY, ETH_MNEMONIC*;
  - eth_sendRawTransaction and eth_sendTransaction in any command;
  - forms that hide what runs, when cast is involved: $'...' quoting, ${IFS},
    xargs, shell functions, a mention of cast that is not a plain cast word,
    and anything that cannot be parsed.

A hook cannot fully parse a shell, so this is one layer, not a sandbox. The second
is the skill's allowed-tools: a disguised command does not match Bash(cast:*), so
Claude Code asks the user before running it. Agents without hook support follow
the same rules from SKILL.md's prose.
"""

import json
import re
import shlex
import sys

FORK_URLS = {"http://127.0.0.1:28545"}
WRITE_SUBCOMMANDS = {"send", "s", "rpc", "rp"}
NEVER_SUBCOMMANDS = {"mktx": "cast mktx signs a transaction", "m": "cast mktx signs a transaction",
                     "publish": "cast publish broadcasts a signed transaction",
                     "p": "cast publish broadcasts a signed transaction"}
WALLET_SIGNING = {"sign", "s", "sign-auth", "sa", "new", "n", "new-mnemonic", "nm", "import", "i",
                  "private-key", "pk", "decrypt-keystore", "dk", "change-password", "cp"}
SECRET_FLAGS = ("--private-key", "--private-keys", "--mnemonic", "--mnemonic-passphrase", "--mnemonic-index",
                "--mnemonic-indexes", "--mnemonic-derivation-path", "--mnemonic-derivation-paths", "--account",
                "--keystore", "--keystores", "--password", "--password-file", "--ledger", "--trezor", "--aws",
                "--gcp", "--turnkey", "--interactive", "--interactives", "--hd-path")
SHORT_SECRET_FLAGS = {"-l", "-i", "-t"}
SECRET_ENV = re.compile(r"\bETH_(KEYSTORE\w*|PASSWORD|PRIVATE_KEY|MNEMONIC\w*)\s*=")
SEND_METHODS = re.compile(r"eth_send(raw)?transaction", re.IGNORECASE)
CAST_WORD = re.compile(r"(?<![\w.-])cast(?![\w.-])")
OPERATORS = {";", "&&", "||", "|", "&", "(", ")", "|&", ";;", "{", "}"}
MAX_DEPTH = 4


def _plain(text: str) -> str:
    """The command with quotes and backslashes removed, roughly as the shell would join words."""
    return re.sub(r"[\"'\\]", "", text)


def _is_cast(token: str) -> bool:
    token = token.lstrip("`(")
    return token == "cast" or token.endswith("/cast")


def _segments(tokens):
    """Split a token list at shell operators."""
    current = []
    for token in tokens:
        if token in OPERATORS or set(token) <= set(";&|(){}"):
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
    for arg in args:
        if arg in SHORT_SECRET_FLAGS or (arg.startswith("-") and not arg.startswith("--")
                                         and len(arg) > 2 and set(arg[1:]) & {"l", "i", "t"}):
            return f"{arg} selects a hardware or interactive signer; the bidder skill never signs."
    words = [a for a in args if not a.startswith("-")]
    if not words:
        return None
    sub = words[0]
    if sub == "wallet":
        if len(words) > 1 and words[1] in WALLET_SIGNING:
            return f"cast wallet {words[1]} handles keys; the bidder skill never does. The user signs in their own wallet."
        return None
    if sub in NEVER_SUBCOMMANDS:
        return f"{NEVER_SUBCOMMANDS[sub]}; the bidder skill never does."
    if sub not in WRITE_SUBCOMMANDS:
        return None
    url = _flag_value(args, "--rpc-url") or _flag_value(args, "-r")
    if url not in FORK_URLS:
        return (f"cast {sub} may only target the skill's local fork, written literally as "
                "--rpc-url http://127.0.0.1:28545 (variables cannot be checked before the shell expands them). "
                "Real-network transactions are signed and sent by the user.")
    if sub in ("send", "s") and "--unlocked" not in args:
        return "cast send on the fork must use --unlocked with the placeholder sender, so no key is ever used."
    return None


def _tokens(line: str):
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""  # bash starts a comment only at the start of a word; never guess
    return list(lexer)


def check(command: str, depth: int = 0):
    """Return a reason to block the command, or None to allow it."""
    if not isinstance(command, str):
        return None
    plain = _plain(command)
    if SEND_METHODS.search(plain):
        return "Sending transactions over RPC is not allowed in the bidder skill; the user signs and sends."
    if SECRET_ENV.search(plain):
        return "Setting a keystore, password or key variable is not allowed in the bidder skill."
    for flag in SECRET_FLAGS:
        if re.search(rf"(^|[\s=]){re.escape(flag)}(?=$|[\s=])", plain):
            return f"{flag} is a wallet or key flag; the bidder skill never handles keys."
    if "$'" in command:
        return "$'...' quoting cannot be checked; write the command plainly."
    if not CAST_WORD.search(plain):
        return None
    if depth > MAX_DEPTH:
        return "Command nesting is too deep to check."
    if re.search(r"\$\{?IFS", command):
        return "IFS tricks hide what runs; write cast commands plainly."
    if re.search(r"\bxargs\b", plain):
        return "xargs hides cast's arguments from this check; write cast commands plainly."
    if re.search(r"(\w+\s*\(\s*\)\s*\{|\bfunction\s+\w+)", plain):
        return "A shell function around cast hides what runs; write cast commands plainly."
    found_cast = False
    # Each line is its own command list: shlex treats a newline as plain whitespace.
    for line in command.splitlines():
        if not line.strip():
            continue
        try:
            tokens = _tokens(line)
        except ValueError:
            return ("This command mentions cast but cannot be parsed, so it cannot be checked. Run the cast command "
                    "on its own line and read its output (use --json), instead of piping it into a multi-line script.")
        for segment in _segments(tokens):
            for i, token in enumerate(segment):
                if _is_cast(token):
                    found_cast = True
                    reason = _check_cast(segment[i + 1:])
                    if reason:
                        return reason
                elif CAST_WORD.search(token) and any(c.isspace() for c in token):
                    # A quoted script, as in: bash -c "cast send ...".
                    reason = check(token, depth + 1)
                    if reason:
                        return reason
                    found_cast = True
    if not found_cast and depth == 0:
        return "cast appears in a form this check cannot follow; write cast commands plainly."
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
