"""The DGX setup hands no human group the KEAP RO token or the proxy secret.

bootstrap/minimal-linux-dgx/setup-root.sh wrote KEAP_AGENT_TOKEN_RO into
/etc/nos/keap.env (root:nos-users 0640) — a token that reads every table,
OpenHuman memory included — and KEAP_PROXY_SHARED_SECRET (forges any identity)
into keap-rw.env for nos-maintainers. A user reaches KEAP as themselves: the
identity outpost socket or a per-user Authentik token (keap-mcp-door).
Operator ruling 2026-12-11 (N5). Rotation of the leaked values is a live step.
No exemption: keap-compose.env is root:root 0600, compose runs under sudo
(operator ruling 2026-12-11, NF6) — and the gate pins both owner and mode
(operator ruling 2026-12-11 (keap-compose.env root:root 0600)).
"""
from __future__ import annotations

import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[2]
SETUP = REPO / "bootstrap" / "minimal-linux-dgx" / "setup-root.sh"
SECRETS = ("KEAP_AGENT_TOKEN_RO", "KEAP_PROXY_SHARED_SECRET")
HUMAN_GROUPS = {"nos-users", "nos-managers", "nos-maintainers"}
COMPOSE_ENV = "/etc/nos/keap-compose.env"   # every KEAP token


def _writes(text: str) -> tuple[dict[str, str], dict[str, str]]:
    """(path → group, path → written content) from install/chown and cat/printf/echo."""
    groups: dict[str, str] = {}
    content: dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        for m in re.finditer(r"\binstall\b[^;\n]*?-g\s+(\S+)([^;\n]*)", ln):
            dest = re.findall(r"\s(/[\w./-]+)", m.group(2))   # the last path is the target
            if dest:
                groups[dest[-1]] = m.group(1)
        for m in re.finditer(r"\bchown\s+(?:-\w+\s+)*\S*:(\S+)\s+(/[\w./-]+)", ln):
            groups[m.group(2)] = m.group(1)
        heredoc = re.search(r"\bcat\s+>\s*(/[\w./-]+)\s*<<-?\s*'?(\w+)'?", ln)
        if heredoc:
            path, end = heredoc.groups()
            body = []
            i += 1
            while i < len(lines) and lines[i].strip() != end:
                body.append(lines[i])
                i += 1
            content[path] = content.get(path, "") + "\n".join(body)
        else:
            for m in re.finditer(r"\b(?:printf|echo)\b(.*?)>\s*(/[\w./-]+)", ln):
                content[m.group(2)] = content.get(m.group(2), "") + m.group(1)
        i += 1
    return groups, content


def test_parser_sees_the_human_env_files():
    groups, content = _writes(SETUP.read_text())
    assert groups.get("/etc/nos/keap.env") == "nos-users", "keap.env no longer installed for nos-users — re-aim this gate"
    assert groups.get("/etc/nos/keap-rw.env") == "nos-maintainers", "keap-rw.env group moved — re-aim this gate"
    assert "/etc/nos/keap.env" in content and "/etc/nos/keap-rw.env" in content, "parser no longer sees the writes"


def test_no_human_group_file_gets_the_ro_token_or_proxy_secret():
    groups, content = _writes(SETUP.read_text())
    leaks = [
        f"{path} (group {groups[path]}) gets {name}"
        for path, body in content.items()
        if groups.get(path) in HUMAN_GROUPS
        for name in SECRETS
        if name in body
    ]
    assert not leaks, "a human group can read a shared KEAP secret: " + "; ".join(leaks)


def test_keap_compose_env_is_root_root_0600():
    text = SETUP.read_text()
    path = re.escape(COMPOSE_ENV)
    owners = re.findall(r"\bchown\s+(?:-\w+\s+)*(\S+)\s+" + path + r"\b", text)
    modes = re.findall(r"\bchmod\s+(?:-\w+\s+)*(\S+)\s+" + path + r"\b", text)
    assert owners and owners[-1] == "root:root", f"{COMPOSE_ENV} owner is {owners[-1:] or 'never set'}, want root:root"
    assert modes and modes[-1] == "0600", f"{COMPOSE_ENV} mode is {modes[-1:] or 'never set'}, want 0600"
