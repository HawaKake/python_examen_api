from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://xaalis:xaalis@127.0.0.1:5433/xaalis?ssl=disable"
    key_pepper: str = "dev-pepper"
    jwt_secret: str = "dev-jwt-secret-change-me-32-bytes-minimum"
    jwt_ttl_seconds: int = 3600
    admin_email: str = "admin@xaalis.sn"
    admin_password: str = "admin"
    # Pool de connexions PAR PROCESSUS : 4 processus API x 16 + worker 16 = 80 < max_connections
    db_pool_size: int = 8
    db_max_overflow: int = 8
    db_pool_timeout: float = 10.0
    redis_url: str = "redis://127.0.0.1:6379/0"
    rate_limit_backend: str = "redis"  # "redis" | "memory"
    rate_limit_per_key: int = 100  # XG-13 : requêtes / minute / clé
    rate_limit_payer_intents: int = 20  # XG-13 : créations d'intent / minute / payeur
    max_body_bytes: int = 1_048_576  # API4
    sse_poll_seconds: float = 0.5
    operators_url: str = "http://127.0.0.1:8100"
    gateway_public_url: str = "http://127.0.0.1:8000"
    operator_secret: str = "dev-operator-secret"
    statement_anomalies: bool = True  # le simulateur injecte des anomalies dans les relevés
    # Données de démo (valeurs factices, jamais utilisables en production)
    seed_demo: bool = False
    demo_secret_key: str = "sk_test_demo_xaalis_00000000000000000000"
    demo_public_key: str = "pk_test_demo_xaalis_00000000000000"
    demo_signing_secret: str = "sig_demo_xaalis_00000000000000000000"
    demo_webhook_secret: str = "whsec_demo_xaalis_00000000000000000"
    demo_webhook_url: str = "http://merchant-demo:8200/webhooks"


settings = Settings()
