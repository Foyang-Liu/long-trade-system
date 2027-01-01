"""Settings from config.yaml, secrets from .env.agents. The service's own secrets in .env are never read here."""
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from agents import AgentError
from quant_service.advice.run_files import run_files_folder
from quant_service.config import AGENTS_ENV, AgentSettings, agent_settings, read_env_file


@dataclass(frozen=True)
class Settings:
    agents: AgentSettings
    logs: Path
    anthropic_key: str = field(repr=False)
    trader_key: str = field(repr=False)
    sec_contact: str = field(repr=False)
    researcher_key: str = field(default="", repr=False)  # Empty: the Researcher does not run.

    @property
    def spending_file(self) -> Path:
        return self.logs.with_name("agent-spending.jsonl")

    @property
    def lock_file(self) -> Path:
        """Held by `agents run`."""
        return self.logs.with_name("agents.lock")


def load_settings(root: Path, needed: tuple[str, ...]) -> Settings:
    """`needed`: the names in .env.agents that this command cannot do without."""
    path = root / "config.yaml"
    if not path.exists():
        raise AgentError(f"config.yaml not found in {root}. Run this from the project folder.")
    raw, env = yaml.safe_load(path.read_text()), read_env_file(root / AGENTS_ENV)
    missing = [name for name in needed if not env.get(name)]
    if missing:
        raise AgentError(f"{AGENTS_ENV} has no {' and no '.join(missing)}. Run 'uv run quant keys', which makes the "
                         "file and adds the agents' keys. Then fill in the rest. The file explains each line.")
    contact = env.get("SEC_CONTACT", "")
    if "SEC_CONTACT" in needed and ("@" not in contact or not contact.isascii() or not contact.isprintable()):
        raise AgentError(f"{AGENTS_ENV}: SEC_CONTACT must be an email address")
    return Settings(agent_settings(raw["agents"]), run_files_folder(root / raw["database"]),
                    env.get("ANTHROPIC_API_KEY", ""), env.get("TRADER_KEY", ""), contact,
                    env.get("RESEARCHER_KEY", ""))
