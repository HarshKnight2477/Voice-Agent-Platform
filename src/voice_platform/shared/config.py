"""Typed application settings, loaded from environment variables and an optional .env file.

Secrets are wrapped in SecretStr so they never appear in logs or reprs.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Literal

from pydantic import Field, PostgresDsn, RedisDsn, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Environment = Environment.LOCAL
    app_name: str = "voice-platform"
    log_level: str = "INFO"
    log_json: bool = True

    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)

    # Runtime connection: the restricted app role, subject to row-level security.
    database_url: PostgresDsn
    # Owner connection used only by migrations and `db-setup`. Never used by the API.
    migration_database_url: PostgresDsn | None = None
    # Password assigned to the app role by `db-setup` (must match DATABASE_URL).
    app_db_password: SecretStr | None = None
    redis_url: RedisDsn
    # Give up on a database that doesn't answer, so a caller is never left waiting on it.
    database_connect_timeout_seconds: float = Field(default=3.0, gt=0, le=60)
    database_command_timeout_seconds: float = Field(default=10.0, gt=0, le=300)

    app_secret_key: SecretStr
    # Encrypts stored secrets (carrier passwords, integration tokens). Comma-separated Fernet
    # keys, newest first, to allow rotation.
    credentials_master_key: SecretStr | None = None

    # The website runs somewhere else (Vercel) and reaches this API over the internet. When set,
    # only requests carrying this secret are answered; the website adds it on its own server.
    web_proxy_secret: SecretStr | None = Field(default=None, min_length=32)
    # Accounts on these domains can't be made or signed in to here (the test accounts, whose
    # password is in the code, on the copy of the API that the internet reaches).
    refused_email_domains: list[str] = Field(default_factory=list)

    # Where the dashboard lives; used to build links in account emails.
    public_app_url: str = "http://127.0.0.1:3000"
    # Browser origins allowed to call the API with cookies. Defaults to public_app_url.
    cors_allowed_origins: list[str] = Field(default_factory=list)
    # LLM_PROVIDER, SPEECH_PROVIDER and EMBEDDING_PROVIDER are what the platform uses until
    # its operator connects online services on the "AI services" page, which then come first.
    # "none" = nothing until then (right for a hosted server without a graphics card).
    # LLM provider. Agents choose a tier; these map tiers to the provider's model ids.
    llm_provider: Literal["anthropic", "ollama", "none"] = "anthropic"
    anthropic_api_key: SecretStr | None = None
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_keep_alive: str = "30m"  # keep the model loaded on the GPU between calls
    llm_model_fast: str | None = None
    llm_model_balanced: str | None = None
    llm_model_deep: str | None = None
    # Live calls can't wait long: fail fast and let the runtime fall back or escalate.
    llm_timeout_seconds: float = Field(default=8.0, gt=0, le=120)
    llm_max_retries: int = Field(default=1, ge=0, le=5)
    # The longest a caller waits for the model on one step of a reply, over all retries and
    # fallback models. After that the agent apologises and offers a person.
    llm_reply_budget_seconds: float = Field(default=15.0, gt=0, le=300)
    # Re-run a request the model declined for safety reasons on a fallback model (server-side).
    llm_refusal_fallback: bool = True

    # Default LiveKit deployment. More deployments (staging, regions) are added as records later.
    livekit_url: str = "ws://127.0.0.1:7880"
    livekit_api_key: str = "devkey"
    livekit_api_secret: SecretStr = SecretStr("secret")
    # The address browsers use for test calls, when it differs from the one this server uses
    # (hosted: wss://livekit.example.com for browsers, http://livekit:7880 inside the network).
    livekit_public_url: str = ""
    # Dispatch name the agent worker registers under. Explicit dispatch only.
    # Where phone providers send calls, as host:port, for the Phone numbers page. Empty = this
    # server can't be reached from the phone network yet, and the page says so.
    sip_public_address: str = ""
    livekit_agent_name: str = "voice-agent"
    # Agent worker: processes kept ready for the next call, and how long a stopping worker
    # waits for calls in progress to finish (never cut a call short on a deploy).
    worker_idle_processes: int = Field(default=1, ge=0, le=32)
    # Calls one worker takes at once (0 = 4 per processor core). It also takes no new calls
    # while its processor is over 70% busy.
    worker_max_calls: int = Field(default=0, ge=0, le=1000)
    worker_drain_timeout_seconds: int = Field(default=3600, ge=0, le=4 * 3600)
    # Recordings: the egress service writes to recordings_egress_path (inside its container);
    # the API reads the same files from recordings_dir (on this machine).
    recordings_egress_path: str = "/out"
    recordings_dir: str = ".recordings"
    recordings_enabled: bool = True  # needs the egress service (compose profile)
    # Knowledge: embeddings (ollama = real local model; hashing = no-download stand-in),
    # where uploads are kept, and limits.
    embedding_provider: Literal["ollama", "hashing", "none"] = "ollama"
    embedding_model: str = "bge-m3"
    embedding_dimensions: int = 1024
    embedding_on_cpu: bool = True  # see OllamaEmbeddingProvider
    knowledge_dir: str = ".knowledge"
    knowledge_max_upload_mb: int = 10
    # What one business can keep, so nobody fills the disk for everybody.
    knowledge_max_documents: int = Field(default=500, ge=1)
    knowledge_max_total_mb: int = Field(default=500, ge=1)
    knowledge_worker_in_api: bool = True  # process documents inside the API process (dev)
    # Run agent tests inside the API process. Turn off when a separate runner is deployed.
    agent_tests_worker_in_api: bool = True
    # How similar a passage must be to the question to be used (cosine, 0..1). Empty =
    # the default for the embedding provider. Tune with the knowledge test endpoint.
    knowledge_min_similarity: float | None = None
    # Google Calendar sign-in (create an OAuth client in Google Cloud; redirect URI:
    # <PUBLIC_APP_URL>/api/v1/integrations/oauth/google/callback). Empty = not offered.
    google_oauth_client_id: str = ""
    google_oauth_client_secret: SecretStr | None = None

    @property
    def effective_min_similarity(self) -> float:
        if self.knowledge_min_similarity is not None:
            return self.knowledge_min_similarity
        # bge-m3, measured on a sample cafe document: answers scored 0.50-0.63, unrelated
        # questions (weather, insurance, haircuts) at most 0.43.
        return 0.15 if self.embedding_provider == "hashing" else 0.47

    test_call_token_ttl_minutes: int = Field(default=10, ge=1, le=60)

    # Speech. "local" = free open-source servers from compose.yaml (profile "speech").
    speech_provider: Literal["local", "none"] = "local"
    local_stt_url: str = "http://127.0.0.1:8001/v1"
    # distil-small.en: far fewer invented words on phone audio than base.en, still CPU-fast.
    local_stt_model: str = "Systran/faster-distil-whisper-small.en"
    local_tts_url: str = "http://127.0.0.1:8880/v1"
    local_tts_voice: str = "af_heart"

    # Call costs. Prices come from a versioned price book (a data file, never code): the
    # bundled one prices the free local stack and LiveKit Cloud; point this at your own copy
    # when hosting to add the providers you use. Provider costs are internal: businesses see
    # them only when show_costs_to_businesses is on (handy when you run the platform yourself).
    price_book_path: str | None = None
    show_costs_to_businesses: bool = False

    # Voice activity detection (Silero), shared by every provider. Tuned for phone lines:
    # a sound must be clearly speech (threshold) and last a moment (min speech) before it
    # counts, so taps, breaths and background noise don't start or interrupt a turn.
    vad_activation_threshold: float = Field(default=0.6, ge=0.3, le=0.95)
    vad_min_speech_seconds: float = Field(default=0.2, ge=0.05, le=1.0)
    # Every reply waits this long. A pause inside a sentence is caught by voice/listening.py.
    vad_min_silence_seconds: float = Field(default=0.45, ge=0.2, le=2.0)

    # Account emails (verify email, reset password, invitations). "console" prints them, for
    # local development only; hosted environments send through an SMTP server.
    email_provider: Literal["console", "smtp"] = "console"
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: SecretStr | None = None
    smtp_from: str = ""
    smtp_starttls: bool = True

    # Who runs the platform: told when backups stop or the disk is nearly full (operations.py),
    # and the only account that can open the "AI services" page (after confirming the email).
    operator_email: str = ""
    # Who may create an account: "open" = anyone, "listed" = addresses on the operator's list,
    # "closed" = nobody new. The operator, and people a business invited, always can. Empty =
    # open on this PC, closed when hosted. The operator can change it on the same page.
    # Behind a website (WEB_PROXY_SECRET), "open" on that page counts only if this says "open" too.
    signup: Literal["", "open", "listed", "closed"] = ""
    # Multiplies how often one visitor may sign up, sign in or reset a password before "Too many
    # attempts". 1 = strict. Higher suits people who share one internet address, such as an office.
    # Tries of two-step codes and emails sent to one person stay strict.
    sign_in_tries_factor: int = Field(default=1, ge=1, le=100)
    # The operator needs two-step sign-in before changing anything on that page. Empty = only
    # when hosted. two_step_issuer is the name authenticator apps show next to the code.
    operator_two_step: Literal["", "required", "optional"] = ""
    two_step_issuer: str = "Vaani"
    # Where the backup service notes the time of its last good backup. Empty = no backups here.
    backup_status_file: str = ""
    backup_every_hours: int = Field(default=6, ge=1, le=168)

    # Requests per minute per signed-in session (or per IP when signed out).
    api_rate_limit_per_minute: int = Field(default=600, ge=10)
    # Outgoing calls a business can start per hour: caps the damage (toll fraud) if an
    # account is taken over. Live calls are never cut off; only new ones are refused.
    outbound_calls_per_hour: int = Field(default=60, ge=1, le=10_000)
    # Over all businesses together. Keep it just under what the server and the connected
    # services can take: callers over it hear that the lines are busy, instead of a call that
    # stutters. 0 = no limit. The operator can change it on the "AI services" page.
    calls_at_once_total: int = Field(default=0, ge=0, le=100_000)
    # What one business may use. A business can have its own limits (cli set-limits). When the
    # month is used up, new outgoing and test calls are refused; incoming calls are still
    # answered, and no call is ever cut off. 0 minutes or budget = no limit.
    calls_at_once_per_business: int = Field(default=10, ge=1, le=10_000)
    monthly_minutes_per_business: int = Field(default=1000, ge=0)
    monthly_budget_usd_per_business: float = Field(default=50.0, ge=0)
    session_ttl_hours: int = Field(default=24 * 14, ge=1, le=24 * 90)
    # Secure cookies need HTTPS. Defaults on; .env sets it false only for local http.
    cookie_secure: bool = True

    @model_validator(mode="after")
    def _check_production_safety(self) -> Settings:
        if self.hosted:
            if len(self.app_secret_key.get_secret_value()) < 32:
                raise ValueError("APP_SECRET_KEY must be at least 32 characters outside local/test")
            if not self.credentials_master_key:
                raise ValueError("CREDENTIALS_MASTER_KEY must be set outside local/test")
            if self.livekit_api_key == "devkey":
                raise ValueError(
                    "LIVEKIT_API_KEY must not be the development key outside local/test"
                )
            if not self.cookie_secure:
                raise ValueError("COOKIE_SECURE must be true outside local/test")
            self._check_hosted()
        return self

    def _check_hosted(self) -> None:
        """Settings that only make sense on this PC, refused when the platform is hosted."""
        problems: list[str] = []
        if not self.public_app_url.startswith("https://"):
            problems.append("PUBLIC_APP_URL must start with https://")
        if not self.browser_livekit_url.startswith("wss://"):
            problems.append("LIVEKIT_PUBLIC_URL (or LIVEKIT_URL) must start with wss://")
        if len(self.livekit_api_secret.get_secret_value()) < 32:
            problems.append("LIVEKIT_API_SECRET must be at least 32 characters")
        if self.email_provider != "smtp" or not (self.smtp_host and self.smtp_from):
            problems.append("EMAIL_PROVIDER must be smtp, with SMTP_HOST and SMTP_FROM set")
        if not self.operator_email:
            problems.append("OPERATOR_EMAIL must be set: it is told when backups stop")
        if self.llm_provider == "anthropic" and not self.anthropic_api_key:
            problems.append("ANTHROPIC_API_KEY must be set when LLM_PROVIDER=anthropic")
        if self.embedding_provider == "hashing":
            problems.append("EMBEDDING_PROVIDER=hashing is a test stand-in; use a real model")
        if problems:
            raise ValueError("; ".join(problems) + f" (APP_ENV={self.app_env.value})")

    @property
    def hosted(self) -> bool:
        return self.app_env in (Environment.STAGING, Environment.PRODUCTION)

    @property
    def operator_needs_two_step(self) -> bool:
        return self.operator_two_step == "required" or (
            self.operator_two_step == "" and self.hosted
        )

    @property
    def signup_default(self) -> str:
        return self.signup or ("closed" if self.hosted else "open")

    @property
    def browser_livekit_url(self) -> str:
        return self.livekit_public_url or self.livekit_url

    @property
    def allowed_origins(self) -> list[str]:
        return self.cors_allowed_origins or [self.public_app_url.rstrip("/")]

    @property
    def is_production(self) -> bool:
        return self.app_env is Environment.PRODUCTION


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Tests override via FastAPI dependency overrides."""
    return Settings()  # values come from the environment / .env
