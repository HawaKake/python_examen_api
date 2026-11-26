from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://xaalis:xaalis@127.0.0.1:5433/xaalis?ssl=disable"
    key_pepper: str = "dev-pepper"
    jwt_secret: str = "dev-jwt-secret-change-me-32-bytes-minimum"
    jwt_ttl_seconds: int = 3600
    admin_email: str = "admin@xaalis.sn"
    admin_password: str = "admin"
    operators_url: str = "http://127.0.0.1:8100"
    gateway_public_url: str = "http://127.0.0.1:8000"
    operator_secret: str = "dev-operator-secret"


settings = Settings()
