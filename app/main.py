"""FastAPI entry point: serves the web UI and the JSON API around the LangGraph workflow.

Run with:  uvicorn app.main:app --reload
"""
import logging
import re
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import rius
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from app import auth, db
from app.agents.workflow import build
from app.auth import current_user, require_support
from app.config import settings
from app.services import guardrails, llm, memory
from app.services.facts import extract_facts

log = logging.getLogger('app')
logging.basicConfig(level=logging.INFO)

BASE = Path(__file__).resolve().parent
THREAD_RE = re.compile(r'^[A-Za-z0-9_-]{6,64}$')
PENDING_REPLY = ('Your refund request for {order_id} (${amount:.2f}) has been submitted. '
                 'A human reviewer must approve it before anything changes; I will update you here.')

state = {'graph': None, 'pool': None, 'pinecone': 'not checked', 'policies_indexed': 0}


def _index_policies():
    """Index the policy documents into Pinecone in the background, so startup stays fast."""
    try:
        state['pinecone'] = 'indexing'
        state['policies_indexed'] = memory.seed_policies(db.policies())['indexed']
        state['pinecone'] = 'ready'
    except Exception as e:
        log.exception('Pinecone policy indexing failed')
        state['pinecone'] = f'error: {e.__class__.__name__}'


@asynccontextmanager
async def lifespan(_app):
    rius.init(api_key=settings.rius_api_key or None, service_name=settings.rius_service_name,
              capture_content=settings.rius_capture_content, disabled=not settings.rius_api_key)
    db.init()
    auth.ensure_support_account()
    # Render closes idle connections, so check each one before use and recycle idle ones.
    pool = ConnectionPool(settings.database_url, max_size=10, open=True, max_idle=120,
                          check=ConnectionPool.check_connection,
                          kwargs={'autocommit': True, 'prepare_threshold': 0, 'row_factory': dict_row})
    saver = PostgresSaver(pool)
    saver.setup()
    state['pool'] = pool
    state['graph'] = build(saver)
    threading.Thread(target=_index_policies, daemon=True).start()
    threading.Thread(target=guardrails.mode, daemon=True).start()  # warm NeMo
    yield
    pool.close()


app = FastAPI(title='Multi-Agent Customer Support', lifespan=lifespan)
app.mount('/static', StaticFiles(directory=BASE / 'static'), name='static')
templates = Jinja2Templates(directory=BASE / 'templates')


# ---------- helpers ----------

def _config(tid):
    return {'configurable': {'thread_id': tid}}


def _check_thread(tid):
    if not THREAD_RE.match(tid):
        raise HTTPException(400, 'Invalid thread id')


def _pending(tid):
    """The refund-approval interrupt this thread is paused on, if any."""
    snap = state['graph'].get_state(_config(tid))
    for task in snap.tasks or ():
        for it in getattr(task, 'interrupts', ()) or ():
            if isinstance(it.value, dict) and it.value.get('type') == 'refund_approval':
                return it.value
    return None


def _trace(tid, since):
    return [{'kind': e['kind'], 'detail': e['detail'], 'at': e['created_at'].isoformat()}
            for e in db.events(tid, since=since)]


def _visible_order(order, scope):
    if not order or (scope is not None and order['customer'] != scope):
        return None
    return order


# ---------- pages ----------

@app.get('/', response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request, 'index.html')


# ---------- auth ----------

class SignupIn(BaseModel):
    name: str = Field(max_length=60)
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


@app.post('/api/auth/signup')
def signup(body: SignupIn, response: Response):
    email = auth.normalize_email(body.email)
    auth.validate_signup(body.name, email, body.password)
    user = db.create_user(email, body.name.strip(), auth.hash_password(body.password))
    if not user:
        raise HTTPException(409, 'An account with this email already exists.')
    auth.start_session(response, user['id'])
    return auth.public_user(user)


@app.post('/api/auth/login')
def login(body: LoginIn, request: Request, response: Response):
    email = auth.normalize_email(body.email)
    ip = request.client.host if request.client else '?'
    auth.check_rate(ip, email)
    user = db.get_user_by_email(email)
    ok = auth.verify_password(body.password, user['password_hash'] if user else auth._DUMMY_HASH)
    if not (user and ok):
        auth.record_failure(ip, email)
        raise HTTPException(401, 'Incorrect email or password.')
    auth.clear_failures(ip, email)
    auth.start_session(response, user['id'])
    return auth.public_user(user)


@app.post('/api/auth/logout')
def logout(request: Request, response: Response):
    auth.end_session(request, response)
    return {'ok': True}


@app.get('/api/auth/me')
def me(user=Depends(current_user)):
    return auth.public_user(user)


# ---------- API ----------

class ChatIn(BaseModel):
    thread_id: str
    message: str = Field(min_length=1, max_length=2000)


class DecisionIn(BaseModel):
    approved: bool


@app.get('/api/health')
def health(_user=Depends(current_user)):
    try:
        db.ping(); database = 'ok'
    except Exception as e:
        database = f'error: {e.__class__.__name__}'
    return {'database': database, 'pinecone': state['pinecone'],
            'policies_indexed': state['policies_indexed'],
            'guardrails': guardrails.mode() if settings.enable_nemo else 'local',
            'tracing': 'rius' if settings.rius_api_key else 'off',
            'provider': llm.provider(),
            'chat_model': llm.chat_model_name(), 'embed_model': llm.embed_model_name()}


@app.post('/api/chat')
def chat(body: ChatIn, user=Depends(current_user)):
    tid = body.thread_id; text = body.message.strip()
    _check_thread(tid)
    if not text:
        raise HTTPException(400, 'Message is empty')
    if db.claim_thread(tid, user['id'], text) != user['id']:
        raise HTTPException(404, 'Conversation not found')
    pending = _pending(tid)
    if pending:
        raise HTTPException(409, {'message': 'This conversation is waiting for a human refund decision.',
                                  'approval': pending})
    since = db.now()
    db.message(tid, 'user', text)
    db.touch_thread(tid)

    allowed, reason = guardrails.check_input(text)
    if not allowed:
        db.event(tid, 'guardrail_block', {'reason': reason})
        db.message(tid, 'assistant', guardrails.REFUSAL)
        return {'answer': guardrails.REFUSAL, 'status': 'blocked', 'intent': None,
                'trace': _trace(tid, since)}

    # Store only facts the user stated explicitly, per user: Postgres is the record, Pinecone the index.
    mk = auth.memory_key(user['id'])
    new_facts = extract_facts(text)
    # Remember an order number only if it is this user's, so another customer's order never becomes "your order".
    if 'order_id' in new_facts and not _visible_order(db.get_order(new_facts['order_id']), auth.order_scope(user)):
        del new_facts['order_id']
    for k, v in new_facts.items():
        db.save_fact(mk, k, v)
        try:
            memory.upsert_fact(mk, k, v)
        except Exception:
            log.exception('Semantic memory write failed for %s', k)
    if new_facts:
        db.event(tid, 'memory_write', {'keys': sorted(new_facts)})

    try:
        result = state['graph'].invoke({'question': text, 'thread_id': tid, 'memory_key': mk,
                                        'customer': auth.order_scope(user)}, _config(tid))
    except Exception as e:
        log.exception('Workflow failed')
        db.event(tid, 'error', {'type': e.__class__.__name__})
        raise HTTPException(502, f'The support agents failed to answer ({e.__class__.__name__}).')

    pending = _pending(tid)
    if pending:
        answer = PENDING_REPLY.format(order_id=pending['order_id'], amount=pending['amount'])
        db.message(tid, 'assistant', answer)
        return {'answer': answer, 'status': 'awaiting_approval', 'approval': pending,
                'intent': 'refund', 'order_id': pending['order_id'], 'trace': _trace(tid, since)}

    answer = result.get('answer') or 'Sorry, I could not produce an answer.'
    db.message(tid, 'assistant', answer)
    return {'answer': answer, 'status': 'answered', 'intent': result.get('intent'),
            'order_id': result.get('order_id') or None, 'trace': _trace(tid, since)}


@app.get('/api/threads')
def threads(user=Depends(current_user)):
    return db.list_threads(user['id'])


@app.get('/api/threads/{tid}')
def thread(tid: str, user=Depends(current_user)):
    _check_thread(tid)
    owner_id = db.thread_owner(tid)
    if owner_id is None and user['role'] != 'support':
        # A conversation not started yet (no message sent) is simply empty.
        return {'messages': [], 'facts': db.facts(auth.memory_key(user['id'])), 'approval': None,
                'trace': [], 'order': None}
    if owner_id != user['id'] and user['role'] != 'support':
        raise HTTPException(404, 'Conversation not found')
    # Show the owner's memory and orders, so support sees what the customer's assistant sees.
    owner = user if owner_id == user['id'] else (db.get_user(owner_id) if owner_id else None)
    mk = auth.memory_key(owner_id) if owner_id else tid
    known = db.facts(mk)
    scope = auth.order_scope(owner) if owner else None
    order = _visible_order(db.get_order(known['order_id']), scope) if known.get('order_id') else None
    return {'messages': db.history(tid, limit=200), 'facts': known,
            'approval': _pending(tid), 'trace': _trace(tid, None), 'order': order}


@app.delete('/api/threads/{tid}')
def delete_thread(tid: str, user=Depends(current_user)):
    _check_thread(tid)
    return {'deleted': db.delete_thread(tid, user['id'])}


@app.get('/api/orders')
def orders(user=Depends(current_user)):
    return db.list_orders(auth.order_scope(user))


@app.get('/api/orders/{order_id}')
def order(order_id: str, user=Depends(current_user)):
    o = _visible_order(db.get_order(order_id.upper()), auth.order_scope(user))
    if not o:
        raise HTTPException(404, 'Order not found')
    return o


@app.get('/api/policies')
def policies(_user=Depends(current_user)):
    return db.policies()


@app.get('/api/refunds')
def refunds(decision: str | None = None, _user=Depends(require_support)):
    return db.list_refund_requests(decision)


@app.post('/api/refunds/{request_id}/decision')
def decide(request_id: str, body: DecisionIn, _user=Depends(require_support)):
    req = db.get_refund_request(request_id)
    if not req:
        raise HTTPException(404, 'Unknown refund request')
    if req['decision'] != 'pending':
        raise HTTPException(409, f"Already decided: {req['decision']}")
    tid = req['thread_id']
    pending = _pending(tid)
    if pending and pending.get('request_id') == request_id:
        # Resume the paused graph; approval_agent records the decision and answer_agent replies.
        result = state['graph'].invoke(Command(resume={'approved': body.approved}), _config(tid))
        answer = result.get('answer', '')
        outcome = db.get_refund_request(request_id)['decision']
    else:
        # The graph run is gone (e.g. server restarted without the checkpoint); decide in the DB.
        outcome = db.decide_refund_request(request_id, body.approved)
        answer = {'approved': 'The human reviewer approved the refund request. The order record was updated; '
                              'no payment gateway transfer was executed.',
                  'rejected': 'The human reviewer rejected this refund request.'}.get(
                      outcome, f'Refund request outcome: {outcome}.')
        db.event(tid, 'approval_decision', {'decision': outcome, 'order_id': req['order_id']})
    db.message(tid, 'assistant', answer)
    return {'outcome': outcome, 'answer': answer, 'thread_id': tid}


@app.post('/api/admin/reindex')
def reindex(_user=Depends(require_support)):
    _index_policies()
    return {'pinecone': state['pinecone'], 'policies_indexed': state['policies_indexed']}
