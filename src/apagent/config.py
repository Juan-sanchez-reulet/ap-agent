from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="APAGENT_", extra="ignore")

    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    model: str = "anthropic:claude-haiku-5-5"
    requests_per_minute: float = 30.0
    cache_dir: Path = Path(".cache/llm")

    database_url: SecretStr = SecretStr("postgresql://apagent:apagent@localhost:5433/apagent")
    documents_dir: Path = Path("var/documents")
    approval_limit: Decimal = Decimal("1000")  # euros; above it a person always decides

    erp: Literal["fake", "odoo"] = "fake"
    world_path: Path = Path("evals/world.json")  # the fake ERP's data
    odoo_url: str = "http://localhost:8069"
    odoo_db: str = "apagent"
    odoo_api_key: SecretStr | None = None
    vendor_policies_path: Path = Path("config/vendor_policies.example.json")
