from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "MemoryMesh"
    app_env: str = "production"

    database_url: str
    demo_tenant_slug: str = "demo"
    demo_tenant_name: str = "MemoryMesh Demo"

    google_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    jwt_secret_key: str = ""
    jwt_issuer: str = "memorymesh"
    jwt_audience: str = "memorymesh-api"
    access_token_lifetime_minutes: int = Field(default=15, gt=0, le=1_440)
    retrieval_candidate_limit: int = Field(default=1_000, ge=100, le=10_000)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @model_validator(mode="after")
    def require_production_jwt_secret(self) -> "Settings":
        if self.app_env.strip().casefold() != "development":
            secret = self.jwt_secret_key.encode("utf-8")
            if len(secret) < 32 or any(
                marker in self.jwt_secret_key.casefold()
                for marker in ("replace_with", "change-me", "your_api_key", "example")
            ):
                raise ValueError(
                    "JWT_SECRET_KEY must be a configured random secret of at least 32 bytes "
                    "outside development"
                )
        return self


settings = Settings()
