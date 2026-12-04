from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "MemoryMesh"
    app_env: str = "development"

    database_url: str
    demo_tenant_slug: str = "demo"
    demo_tenant_name: str = "MemoryMesh Demo"

    google_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
