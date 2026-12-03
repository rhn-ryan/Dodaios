"""Freebuff CLI planning (PTY-driven).

Freebuff has no headless mode; the PTY runner drives its interactive TUI.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from dodaios.agent_chat import dodaios_harness
from dodaios.agent_chat import runner_cli as _rc
from dodaios.agent_chat.runner_cli.base import (
    CliPlan,
    CliUnavailable,
    _account_env,
    _registry_env,
    _with_identity,
)


def freebuff_argv_prefix() -> list[str]:
    binary = _rc._which(*_rc.CLI_BINARIES["freebuff-cli"])
    if not binary:
        raise CliUnavailable("Freebuff CLI (freebuff) is not installed or not on PATH.")
    return [binary]


def plan_freebuff(
    *,
    prompt: str,
    cwd: Path,
    model: str,
    effort: str,
    permission_mode: str,
    resume: str | None,
    identity: dodaios_harness.Identity | None = None,
    **_unused: Any,
) -> CliPlan:
    """Freebuff's interactive TUI driven over PTY."""
    from dodaios.freebuff.pty_runner import FreebuffPtySession  # noqa: F401

    prompt = _with_identity(prompt, identity, None, compact=True)

    prefix = freebuff_argv_prefix()
    argv = [*prefix, "--cwd", str(cwd), "--trust-agents"]
    if resume:
        argv.extend(["--continue", resume])

    env = _registry_env("freebuff", _account_env("freebuff"))

    return CliPlan(
        argv=argv,
        env=env,
        stdin_text=prompt,
        shape="pty",
        vendor_session=resume,
    )
