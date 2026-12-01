"""Runtime settings.

This module only declares WHICH settings exist and their types. It holds no
values: no URLs, no credentials, nothing about a particular client dataset.

Where values come from, lowest to highest priority:

    1. .env.example   committed defaults (the mock systems' published test
                      credentials, local URLs, local database settings)
    2. .env           local overrides, never committed (e.g. ANTHROPIC_API_KEY)
    3. the process environment, e.g. variables exported in the shell or set
       by Docker Compose. The evaluator points the system at their own
       client systems this way.

Empty values are ignored at every level, so `PAYROLL_URL=` does not wipe out
the default from .env.example. A required setting that is missing everywhere
stops the program at startup with a validation error naming it.
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Files are read relative to the working directory: the repository
        # root when run locally, /srv inside the backend container (where
        # Compose mounts .env.example). A missing file is skipped silently.
        # Later files override earlier ones; real environment variables
        # override both.
        env_file=(".env.example", ".env"),
        # Treat `VAR=` as "not set" so blank values fall through to defaults.
        env_ignore_empty=True,
        # The env files also hold variables meant for other services (e.g.
        # the Postgres container); ignore anything not declared here.
        extra="ignore",
    )

    # --- Files -----------------------------------------------------------
    data_dir: Path  # client files (HR roster, punches, contracts, ...)
    output_dir: Path  # where the scored output files are written

    # --- Our own database --------------------------------------------------
    postgres_user: str
    postgres_password: str
    postgres_db: str
    postgres_host: str
    postgres_port: int

    # --- Client systems (reached only through their APIs) ------------------
    payroll_url: str
    payroll_api_key: str  # sent as the X-API-Key header

    dispatch_url: str
    dispatch_client_id: str  # OAuth 2.0 client credentials
    dispatch_client_secret: str

    finance_url: str
    finance_username: str  # HTTP Basic auth
    finance_password: str

    # --- Model provider ----------------------------------------------------
    # Optional so the data spine still runs without a key; the LLM-based
    # steps check for it and route their work to review when it is absent.
    anthropic_api_key: str | None = None
    anthropic_model: str

    # --- Behaviour ---------------------------------------------------------
    # When true, payroll decisions are computed and logged but never written.
    payroll_dry_run: bool
    # How long to keep reading payroll after writing, waiting for its batch
    # processing to give each submission a final status (POSTED, REJECTED).
    payroll_poll_seconds: float

    # Month being reported on (YYYY-MM). Optional: when blank it is inferred
    # from the clock punches, so a dataset for another month needs no change.
    report_period: str | None = None

    @property
    def database_url(self) -> str:
        """SQLAlchemy connection string built from the Postgres settings."""
        return (
            f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


# Single shared instance; import this rather than constructing Settings again.
settings = Settings()
