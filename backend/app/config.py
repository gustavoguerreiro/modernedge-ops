"""Runtime settings, read from environment variables.

Nothing about a specific dataset lives here: every client-specific value is
derived from the files in DATA_DIR or from the client systems' APIs.
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    data_dir: Path = Path("./data")
    output_dir: Path = Path("./output")
    database_url: str = "postgresql+psycopg://modernedge:modernedge@localhost:5432/modernedge"

    payroll_url: str = "http://localhost:8081"
    dispatch_url: str = "http://localhost:8082"
    finance_url: str = "http://localhost:8083"

    # Client system credentials (as issued in each API's documentation)
    payroll_api_key: str = "assess-7f3c9a"
    dispatch_client_id: str = "me-assess"
    dispatch_client_secret: str = "d1sp4tch-s3cret"
    finance_username: str = "svc_assess"
    finance_password: str = "Q4-close!"

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5-5"

    payroll_dry_run: bool = False


settings = Settings()
