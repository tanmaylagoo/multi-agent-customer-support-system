from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Field names are lowercase; env vars in .env (e.g. DATABASE_URL) still match
    # because pydantic-settings is case-insensitive by default.
    database_url: str = ""

    pinecone_api_key: str = ""
    pinecone_index_name: str = "enterprise-multi-agent"
    pinecone_cloud: str = "aws"
    pinecone_region: str = "us-east-1"

    # Model provider: "gemini" (free Google AI Studio key) or "bedrock" (AWS)
    llm_provider: str = "gemini"
    google_api_key: str = ""
    gemini_chat_model: str = "gemini-flash-lite-latest"
    gemini_embed_model: str = "gemini-embedding-001"

    # Login: the support-agent account is created at startup from these, if missing
    support_email: str = ""
    support_password: str = ""
    support_name: str = "Support Agent"
    cookie_secure: bool = False  # set true when the site is served over HTTPS

    # AWS Configuration
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_region: str = "us-east-1"
    bedrock_chat_model: str = "amazon.nova-lite-v1:0"
    bedrock_embed_model: str = "amazon.titan-embed-text-v2:0"
    aws_session_token: str = ""

    rius_api_key: str = ""
    rius_service_name: str = "enterprise-multi-agent"
    rius_capture_content: bool = False

    # Nemo Guardrails Configuration
    nemo_guardrails_llm_framework: str = ""
    enable_nemo: bool = True

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
