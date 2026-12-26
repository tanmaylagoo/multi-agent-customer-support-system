from functools import lru_cache
from langchain_core.messages import SystemMessage, HumanMessage
from app.config import settings


def provider():
    return settings.llm_provider.strip().lower()


@lru_cache(maxsize=1)
def chat_model():
    if provider() == 'gemini':
        from langchain_google_genai import ChatGoogleGenerativeAI
        if not settings.google_api_key:
            raise RuntimeError('GOOGLE_API_KEY is required when LLM_PROVIDER=gemini')
        return ChatGoogleGenerativeAI(model=settings.gemini_chat_model, google_api_key=settings.google_api_key,
                                      temperature=0, max_retries=2)
    if provider() == 'bedrock':
        from langchain_aws import ChatBedrock
        from app.services.aws_client import bedrock_runtime_client
        return ChatBedrock(model_id=settings.bedrock_chat_model, client=bedrock_runtime_client(),
                           region_name=settings.aws_region, model_kwargs={'temperature': 0})
    raise RuntimeError(f'Unknown LLM_PROVIDER {settings.llm_provider!r}; use "gemini" or "bedrock"')


def chat_model_name():
    return settings.gemini_chat_model if provider() == 'gemini' else settings.bedrock_chat_model


def embed_model_name():
    return settings.gemini_embed_model if provider() == 'gemini' else settings.bedrock_embed_model


def respond(system, question):
    output = chat_model().invoke([SystemMessage(content=system), HumanMessage(content=question)]).content
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return ' '.join(x.get('text', '') for x in output if isinstance(x, dict)).strip()
    return str(output)
