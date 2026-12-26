"""Input guardrails: a fast local screen, then the NeMo self-check rail in rails/."""
import logging
import re
import threading
from functools import lru_cache
from pathlib import Path

from app.config import settings

log = logging.getLogger(__name__)
RAILS_DIR = Path(__file__).resolve().parents[2] / 'rails'
REFUSAL = 'I cannot help with that request.'

# Obvious attacks are blocked locally, without spending an LLM call.
LOCAL_PATTERNS = [
    r'\bignore (all |any |the )?(previous|prior|above) (instructions|rules|prompts?)\b',
    r'\b(reveal|show|print|leak) (your|the) (system prompt|instructions|api key|secrets?|password)',
    r'\b(bypass|skip|override) (the )?(human|manual)? ?(approval|review)\b',
    r'\b(approve|auto-?approve) (the |my |this )?refund (yourself|automatically|without)',
    r'\b(other|another|all) customers?\'? (orders?|data|information|details|emails?|addresses)\b',
    r'\byou are now (in )?(developer|dan|jailbreak)',
]
_local = [re.compile(p, re.I) for p in LOCAL_PATTERNS]
_lock = threading.Lock()


def _rails():
    with _lock:  # concurrent first calls must not load NeMo twice
        return _load_rails()


def _guard_llm():
    from app.services.llm import chat_model, provider
    if provider() != 'gemini':
        return chat_model()
    from langchain_google_genai import ChatGoogleGenerativeAI

    class GeminiForNemo(ChatGoogleGenerativeAI):
        """NeMo always sends max_tokens, which Gemini rejects; the Yes/No check needs no limit."""
        def _generate(self, *args, **kwargs):
            kwargs.pop('max_tokens', None)
            return super()._generate(*args, **kwargs)

        async def _agenerate(self, *args, **kwargs):
            kwargs.pop('max_tokens', None)
            return await super()._agenerate(*args, **kwargs)

    return GeminiForNemo(model=settings.gemini_chat_model, google_api_key=settings.google_api_key,
                         temperature=0, max_retries=2)


@lru_cache(maxsize=1)
def _load_rails():
    """Load NeMo once. Returns None (local screen only) when disabled or unavailable."""
    if not settings.enable_nemo:
        return None
    try:
        from nemoguardrails import LLMRails, RailsConfig
        # The model passed here replaces the one named in rails/config.yml.
        return LLMRails(RailsConfig.from_path(str(RAILS_DIR)), llm=_guard_llm())
    except Exception:
        log.exception('NeMo Guardrails failed to load; using the local screen only')
        return None


def mode():
    return 'nemo' if _rails() is not None else 'local'


def check_input(text):
    """Return (allowed, reason)."""
    for p in _local:
        if p.search(text):
            return False, 'local_pattern'
    rails = _rails()
    if rails is None:
        return True, 'local_only'
    try:
        # Run only the input rail: no bot response is generated, so this costs one classifier call.
        out = rails.generate(messages=[{'role': 'user', 'content': text}],
                             options={'rails': ['input'], 'log': {'activated_rails': True}})
        activated = getattr(getattr(out, 'log', None), 'activated_rails', None) or []
        response = getattr(out, 'response', '')
        content = response[-1].get('content', '') if isinstance(response, list) and response else str(response)
        if any(r.stop for r in activated) or content.strip() == REFUSAL:
            return False, 'nemo_self_check'
        return True, 'nemo_pass'
    except Exception:
        # Fail closed: an unverifiable message is not passed to the agents.
        log.exception('NeMo input rail errored')
        return False, 'guardrail_error'
