"""Harbor's own Claude Code agent, with the credential kept off every command line.

Harbor hands an agent's environment to the container as arguments (`exec -e NAME=value`), and it writes a failed
command, arguments and all, into the trial's folder. So one failed review would put the credential on disk, and any
process on the host could read it meanwhile. Here it goes in as a file only its owner reads, which the shell takes in
and removes before Claude Code starts.
"""
from harbor.agents.installed.claude_code import ClaudeCode

from .scan import VARIABLE

PLACE = "/tmp/two-draws-held"


class Reviewer(ClaudeCode):
    _held = None

    def _resolve_auth_env(self):
        env = super()._resolve_auth_env()
        self._held = env.pop(VARIABLE, None)
        return env

    async def exec_as_agent(self, environment, command, env=None, **more):
        if self._held and "--print" in command:
            await self._upload_config_text(environment, content=self._held, remote_path=PLACE, filename="held")
            command = f'export {VARIABLE}="$(cat {PLACE})"; rm -f {PLACE}; {command}'
        return await super().exec_as_agent(environment, command, env=env, **more)
