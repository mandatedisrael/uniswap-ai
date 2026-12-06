#!/usr/bin/env python3
"""Tests for guard_cast.py, the bidder skill's PreToolUse guard."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from guard_cast import check  # noqa: E402

FORK = "http://127.0.0.1:28545"
A = "0x" + "12" * 20
P = "0x000000000000000000000000000000000000dEaD"

ALLOWED = [
    f'cast call "{A}" "clearingPrice()(uint256)" --rpc-url "$RPC_URL"',
    f'cast receipt 0xabc --rpc-url "$PUBLIC_RPC_URL" --json',
    f'cast send "{A}" "checkpoint()" --from "{P}" --unlocked --rpc-url {FORK}',
    f'cast rpc anvil_setBalance "{P}" 0x56BC75E2D63100000 --rpc-url {FORK}',
    f"cast client --rpc-url {FORK}",
    f'anvil --fork-url "$RPC_URL" --port 28545 --auto-impersonate --silent &',
    "cast wallet address --help",
    "python3 verify/verify_mainnet.py exits --auction " + A,
    "ls -la && git status",
    f'cast call "{A}" "bids(uint256)" 3 --rpc-url "$RPC_URL" | cast abi-decode "f()(uint256)"',
    f'cast send "{A}" 0x --from "{P}" --unlocked --rpc-url {FORK} --json',
    'pkill -f "anvil --fork-url .* --port 28545"',
    "cat .claude/hooks/validate-forge-cast.sh",
    "python3 - <<EOF\nprint('broadcast the forecast')\nEOF",
    "grep -i cast notes.md",
    f'cast call "{A}" "symbol()" --rpc-url "$RPC_URL"\ncast call "{A}" "decimals()(uint8)" --rpc-url "$RPC_URL"',
]

BLOCKED = [
    # Real network, or a fork URL the hook cannot check.
    f'cast send "{A}" "checkpoint()" --from "{P}" --unlocked --rpc-url "$RPC_URL"',
    f'cast send "{A}" "checkpoint()" --from "{P}" --unlocked --rpc-url "$FORK"',
    f'cast send "{A}" "checkpoint()" --from "{P}" --unlocked --rpc-url http://127.0.0.1:8545',
    f'cast send "{A}" "checkpoint()" --unlocked',
    f'cast send "{A}" "checkpoint()" --from "{P}" --unlocked --rpc-url=https://ethereum-rpc.publicnode.com',
    f'cast s "{A}" 0x --unlocked -r https://ethereum-rpc.publicnode.com',
    f'cast mktx "{A}" 0x --rpc-url https://ethereum-rpc.publicnode.com',
    f'cast rpc eth_chainId --rpc-url https://base-rpc.publicnode.com',
    # On the fork but able to sign.
    f'cast send "{A}" "checkpoint()" --rpc-url {FORK}',
    # Keys and signing anywhere.
    f'cast send "{A}" 0x --ledger --rpc-url {FORK} --unlocked',
    f'cast call "{A}" 0x --private-key 0x01 --rpc-url "$RPC_URL"',
    f'cast call "{A}" 0x --account=deployer',
    "cast wallet sign hello",
    "cast publish 0x02f8",
    # Hidden in chains, substitutions and nested shells.
    f'echo hi && cast send "{A}" 0x --unlocked --rpc-url https://x.example',
    f'echo $(cast send "{A}" 0x --unlocked --rpc-url https://x.example)',
    f'bash -c "cast send {A} 0x --unlocked --rpc-url https://x.example"',
    f'/usr/local/bin/cast send "{A}" 0x --unlocked --rpc-url https://x.example',
    # Raw sends over curl.
    'curl -s -X POST https://x.example -d \'{"method":"eth_sendRawTransaction","params":["0x02"]}\'',
    # Unparseable.
    'cast send "unterminated',
    # Found by an independent review: signing through mktx, and ways to hide a send.
    f"cast mktx {A} 0x --rpc-url {FORK} -l",
    f"cast mktx {A} 0x --rpc-url {FORK} -i",
    f"cast mktx {A} 0x --unlocked --rpc-url {FORK}",
    f"cast send {A} 0x --unlocked --rpc-url {FORK} -t",
    f"cast send {A} 0x --unlocked\ncast call {A} 'f()' --rpc-url {FORK}",
    f"echo a#; cast send {A} 0x --unlocked --rpc-url https://ethereum-rpc.publicnode.com",
    f"ca''st send {A} 0x --unlocked --rpc-url https://ethereum-rpc.publicnode.com",
    f"ca\\st send {A} 0x --unlocked --rpc-url https://ethereum-rpc.publicnode.com",
    f"$'\\x63ast' send {A} 0x --unlocked --rpc-url https://ethereum-rpc.publicnode.com",
    f"cast call {A} 0x --private-ke''y 0x01 --rpc-url https://ethereum-rpc.publicnode.com",
    f"echo send {A} 0x --unlocked --rpc-url https://ethereum-rpc.publicnode.com | xargs cast",
    f"sh -c 'cast${{IFS}}send${{IFS}}{A}${{IFS}}0x${{IFS}}--unlocked${{IFS}}--rpc-url${{IFS}}https://ethereum-rpc.publicnode.com'",
    f'f(){{ cast "$@"; }}; f send {A} 0x --unlocked --rpc-url https://ethereum-rpc.publicnode.com',
    f"cast send {A} 0x --unlocked --rpc-url http://localhost:28545",
    f"ETH_KEYSTORE_ACCOUNT=deployer cast call {A} 0x",
    f"export ETH_PASSWORD=x; cast call {A} 0x",
    # The skill shows the user's command with a leading "! " for Claude Code's shell mode.
    # The same text run by the agent must stay blocked.
    f"! cast send {A} 0x --value 1000 --ledger --rpc-url https://ethereum-rpc.publicnode.com",
    f"! cast send {A} 0x --unlocked --rpc-url https://ethereum-rpc.publicnode.com",
]


def test_allowed():
    for command in ALLOWED:
        assert check(command) is None, (command, check(command))


def test_blocked():
    for command in BLOCKED:
        assert check(command), command


def test_hook_protocol():
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard_cast.py")

    def run(event):
        return subprocess.run([sys.executable, "-I", script], input=json.dumps(event), capture_output=True, text=True)

    blocked = run({"tool_name": "Bash", "tool_input": {"command": BLOCKED[0]}})
    assert blocked.returncode == 2 and "Blocked by the bidder skill's guard" in blocked.stderr
    assert run({"tool_name": "Bash", "tool_input": {"command": ALLOWED[0]}}).returncode == 0
    assert run({"tool_name": "Read", "tool_input": {"file_path": "x"}}).returncode == 0


def test_skill_hook_finds_the_guard_in_every_install():
    """The SKILL.md hook runs the guard whether the skill came as a plugin or was copied by skills.sh,
    and blocks every command when it cannot find the guard."""
    skill_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    frontmatter = open(os.path.join(skill_dir, "SKILL.md")).read().split("---")[1]
    command = re.search(r"^ +command: '([^']*)'$", frontmatter, re.M).group(1)
    send = json.dumps({"tool_name": "Bash", "tool_input": {"command": BLOCKED[0]}})
    safe = json.dumps({"tool_name": "Bash", "tool_input": {"command": ALLOWED[0]}})

    def run(event, **env):
        clean = {"PATH": os.environ["PATH"], "HOME": env.pop("HOME", "/nonexistent")}
        return subprocess.run(["sh", "-c", command], input=event, capture_output=True, text=True, env={**clean, **env})

    with tempfile.TemporaryDirectory() as tmp:
        for where in ("project/.claude/skills/bidder", "home/.claude/skills/bidder"):
            shutil.copytree(skill_dir, os.path.join(tmp, where))
        plugin_root = os.path.dirname(os.path.dirname(skill_dir))
        project_copy = os.path.join(tmp, "project/.claude/skills/bidder")
        installs = {
            "plugin": {"CLAUDE_PLUGIN_ROOT": plugin_root},
            # Claude Code fills ${CLAUDE_PLUGIN_ROOT} with the skill's own folder for a standalone skill.
            "project copy": {"CLAUDE_PROJECT_DIR": os.path.join(tmp, "project"), "CLAUDE_PLUGIN_ROOT": project_copy},
            "user copy": {"HOME": os.path.join(tmp, "home")},
        }
        for name, env in installs.items():
            blocked = run(send, **dict(env))
            assert blocked.returncode == 2 and "Blocked by the bidder skill's guard" in blocked.stderr, (name, blocked.stderr)
            assert run(safe, **dict(env)).returncode == 0, name
        missing = run(safe, CLAUDE_PROJECT_DIR=os.path.join(tmp, "elsewhere"))
        assert missing.returncode == 2 and "guard_cast.py not found" in missing.stderr, missing.stderr


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  ✓ {name}")
    print(f"\n✓ All {len(tests)} cast-guard tests passed")


if __name__ == "__main__":
    main()
