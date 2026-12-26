"""PostgreSQL is the transactional source of truth; seed data is idempotent."""
import json, threading, uuid
from pathlib import Path
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from app.config import settings


DATA=Path(__file__).resolve().parents[1]/'data'
_pool=None
_pool_lock=threading.Lock()


def connect():
    """A pooled connection; `with connect() as c:` commits on success and rolls back on error.

    Reusing connections avoids a new TLS handshake to the database on every query. Render closes
    idle connections, so each one is checked before use and idle ones are recycled.
    """
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                if not settings.database_url: raise RuntimeError('DATABASE_URL is required')
                _pool=ConnectionPool(settings.database_url,min_size=1,max_size=10,max_idle=120,
                                     check=ConnectionPool.check_connection,kwargs={'row_factory':dict_row},open=True)
    return _pool.connection()


def init():
    with connect() as c:
        c.execute('CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,customer TEXT,status TEXT,amount NUMERIC(12,2),delivered BOOLEAN DEFAULT FALSE,refunded BOOLEAN DEFAULT FALSE)')
        c.execute('CREATE TABLE IF NOT EXISTS events(id UUID PRIMARY KEY,thread_id TEXT,kind TEXT,detail JSONB,created_at TIMESTAMPTZ DEFAULT now())')
        c.execute('CREATE TABLE IF NOT EXISTS messages(id UUID PRIMARY KEY,thread_id TEXT,role TEXT,content TEXT,created_at TIMESTAMPTZ DEFAULT now())')
        c.execute('CREATE TABLE IF NOT EXISTS refund_requests(id UUID PRIMARY KEY,thread_id TEXT NOT NULL,order_id TEXT NOT NULL,decision TEXT NOT NULL,amount NUMERIC(12,2) NOT NULL,created_at TIMESTAMPTZ DEFAULT now(),decided_at TIMESTAMPTZ)')
        c.execute('CREATE TABLE IF NOT EXISTS memory_facts(thread_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, updated_at TIMESTAMPTZ DEFAULT now(), PRIMARY KEY(thread_id,key))')
        c.execute('CREATE TABLE IF NOT EXISTS knowledge_documents(id TEXT PRIMARY KEY,title TEXT,body TEXT,created_at TIMESTAMPTZ DEFAULT now())')
        # Accounts. customer links a login to the orders.customer value whose orders it may see.
        c.execute("CREATE TABLE IF NOT EXISTS users(id UUID PRIMARY KEY,email TEXT UNIQUE NOT NULL,name TEXT NOT NULL,password_hash TEXT NOT NULL,role TEXT NOT NULL DEFAULT 'customer',customer TEXT UNIQUE,created_at TIMESTAMPTZ DEFAULT now())")
        c.execute('CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,created_at TIMESTAMPTZ DEFAULT now(),expires_at TIMESTAMPTZ NOT NULL)')
        c.execute("CREATE TABLE IF NOT EXISTS threads(id TEXT PRIMARY KEY,user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,title TEXT NOT NULL DEFAULT 'New conversation',created_at TIMESTAMPTZ DEFAULT now(),updated_at TIMESTAMPTZ DEFAULT now())")
        c.execute('CREATE INDEX IF NOT EXISTS threads_user_idx ON threads(user_id,updated_at DESC)')
        for o in json.loads((DATA/'orders.json').read_text()):
            c.execute('INSERT INTO orders(id,customer,status,amount,delivered,refunded) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING',(o['id'],o['customer'],o['status'],o['amount'],o['delivered'],o['refunded']))
        for d in json.loads((DATA/'policies.json').read_text()):
            c.execute('INSERT INTO knowledge_documents(id,title,body) VALUES(%s,%s,%s) ON CONFLICT (id) DO NOTHING',(d['id'],d['title'],d['text']))


def event(thread,kind,detail):
    with connect() as c:c.execute('INSERT INTO events(id,thread_id,kind,detail) VALUES(%s,%s,%s,%s::jsonb)',(uuid.uuid4(),thread,kind,json.dumps(detail,default=str)))


def message(thread,role,content):
    with connect() as c:c.execute('INSERT INTO messages(id,thread_id,role,content) VALUES(%s,%s,%s,%s)',(uuid.uuid4(),thread,role,content))


def history(thread,limit=12):
    with connect() as c:return list(reversed(c.execute('SELECT role,content FROM messages WHERE thread_id=%s ORDER BY created_at DESC,id DESC LIMIT %s',(thread,limit)).fetchall()))


def policies():
    with connect() as c:return c.execute('SELECT id,title,body FROM knowledge_documents ORDER BY id').fetchall()


def get_order(order_id):
    with connect() as c:
        row=c.execute('SELECT * FROM orders WHERE id=%s',(order_id,)).fetchone()
        if row:row['amount']=float(row['amount'])
        return row

    
def refund(order_id):
    with connect() as c:return bool(c.execute("UPDATE orders SET refunded=TRUE,status='Refund approved' WHERE id=%s AND refunded=FALSE RETURNING id",(order_id,)).fetchone())



def save_fact(thread_id, key, value):
    with connect() as c:
        c.execute('INSERT INTO memory_facts(thread_id,key,value) VALUES(%s,%s,%s) ON CONFLICT(thread_id,key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()', (thread_id,key,value))


def facts(thread_id):
    with connect() as c:
        return {r['key']: r['value'] for r in c.execute('SELECT key,value FROM memory_facts WHERE thread_id=%s',(thread_id,)).fetchall()}


def record_refund_request(thread_id, order_id, amount):
    with connect() as c:
        existing=c.execute("SELECT id FROM refund_requests WHERE thread_id=%s AND order_id=%s AND decision='pending'",(thread_id,order_id)).fetchone()
        if existing: return str(existing['id'])
        rid=uuid.uuid4()
        c.execute('INSERT INTO refund_requests(id,thread_id,order_id,decision,amount) VALUES(%s,%s,%s,%s,%s)',(rid,thread_id,order_id,'pending',amount))
        return str(rid)


def decide_refund_request(request_id, approved):
    # Lock the request row and order row in one transaction. No duplicate approval.
    with connect() as c:
        req=c.execute('SELECT * FROM refund_requests WHERE id=%s FOR UPDATE',(request_id,)).fetchone()
        if not req: raise ValueError('Unknown refund request')
        if req['decision']!='pending': return req['decision']
        order=c.execute('SELECT * FROM orders WHERE id=%s FOR UPDATE',(req['order_id'],)).fetchone()
        if not order: raise ValueError('Order not found')
        if approved and order['refunded']: outcome='already_refunded'
        elif approved and order['delivered']: outcome='needs_return_review'
        elif approved:
            c.execute("UPDATE orders SET refunded=TRUE,status='Refund approved' WHERE id=%s",(req['order_id'],))
            outcome='approved'
        else: outcome='rejected'
        c.execute('UPDATE refund_requests SET decision=%s,decided_at=now() WHERE id=%s',(outcome,request_id))
        return outcome

# ---- Read helpers for the web UI ----

def list_orders(customer=None):
    """All orders, or only those of one customer when customer is given."""
    with connect() as c:
        if customer is None:
            rows=c.execute('SELECT id,customer,status,amount,delivered,refunded FROM orders ORDER BY id').fetchall()
        else:
            rows=c.execute('SELECT id,customer,status,amount,delivered,refunded FROM orders WHERE customer=%s ORDER BY id',(customer,)).fetchall()
    for r in rows: r['amount']=float(r['amount'])
    return rows


def get_refund_request(request_id):
    with connect() as c:
        return c.execute('SELECT * FROM refund_requests WHERE id=%s',(request_id,)).fetchone()


def list_refund_requests(decision=None, limit=100):
    sql='SELECT id,thread_id,order_id,decision,amount,created_at,decided_at FROM refund_requests'
    args=[]
    if decision: sql+=' WHERE decision=%s'; args.append(decision)
    sql+=' ORDER BY created_at DESC LIMIT %s'; args.append(limit)
    with connect() as c:
        rows=c.execute(sql,args).fetchall()
    for r in rows: r['id']=str(r['id']); r['amount']=float(r['amount'])
    return rows


def events(thread, since=None, limit=60):
    sql='SELECT kind,detail,created_at FROM events WHERE thread_id=%s'
    args=[thread]
    if since is not None: sql+=' AND created_at>=%s'; args.append(since)
    sql+=' ORDER BY created_at DESC LIMIT %s'; args.append(limit)
    with connect() as c:
        return list(reversed(c.execute(sql,args).fetchall()))


def now():
    with connect() as c:
        return c.execute('SELECT now() AS t').fetchone()['t']


def ping():
    with connect() as c:
        c.execute('SELECT 1')


# ---- Accounts, sessions and conversations ----

def _user_row(r):
    if r: r['id']=str(r['id'])
    return r


def get_user(user_id):
    with connect() as c:
        return _user_row(c.execute('SELECT * FROM users WHERE id=%s',(user_id,)).fetchone())


def get_user_by_email(email):
    with connect() as c:
        return _user_row(c.execute('SELECT * FROM users WHERE email=%s',(email,)).fetchone())


def create_user(email,name,password_hash,role='customer',link_demo_customer=True):
    """Create an account. Returns None if the email is taken.

    With link_demo_customer, a new customer is linked to the first sample customer from
    data/orders.json that no account has claimed, so a demo signup has orders to ask about.
    """
    with connect() as c:
        if c.execute('SELECT 1 FROM users WHERE email=%s',(email,)).fetchone(): return None
        customer=None
        if role=='customer' and link_demo_customer:
            row=c.execute('SELECT customer FROM orders WHERE customer NOT IN (SELECT customer FROM users WHERE customer IS NOT NULL) GROUP BY customer ORDER BY MIN(id) LIMIT 1').fetchone()
            customer=row['customer'] if row else None
        uid=uuid.uuid4()
        try:
            c.execute('INSERT INTO users(id,email,name,password_hash,role,customer) VALUES(%s,%s,%s,%s,%s,%s)',(uid,email,name,password_hash,role,customer))
        except psycopg.errors.UniqueViolation:
            return None
    return get_user_by_email(email)


def create_session(token_hash,user_id,expires_at):
    with connect() as c:
        c.execute('DELETE FROM sessions WHERE expires_at<now()')
        c.execute('INSERT INTO sessions(token_hash,user_id,expires_at) VALUES(%s,%s,%s)',(token_hash,user_id,expires_at))


def session_user(token_hash):
    with connect() as c:
        return _user_row(c.execute('SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=%s AND s.expires_at>now()',(token_hash,)).fetchone())


def delete_session(token_hash):
    with connect() as c:
        c.execute('DELETE FROM sessions WHERE token_hash=%s',(token_hash,))


def thread_owner(thread_id):
    with connect() as c:
        row=c.execute('SELECT user_id FROM threads WHERE id=%s',(thread_id,)).fetchone()
    return str(row['user_id']) if row else None


def claim_thread(thread_id,user_id,title):
    """Create the conversation for this user if new; return its owner's id."""
    with connect() as c:
        c.execute('INSERT INTO threads(id,user_id,title) VALUES(%s,%s,%s) ON CONFLICT (id) DO NOTHING',(thread_id,user_id,title[:60] or 'New conversation'))
        return str(c.execute('SELECT user_id FROM threads WHERE id=%s',(thread_id,)).fetchone()['user_id'])


def touch_thread(thread_id):
    with connect() as c:
        c.execute('UPDATE threads SET updated_at=now() WHERE id=%s',(thread_id,))


def list_threads(user_id,limit=100):
    with connect() as c:
        return c.execute('SELECT id,title,updated_at FROM threads WHERE user_id=%s ORDER BY updated_at DESC LIMIT %s',(user_id,limit)).fetchall()


def delete_thread(thread_id,user_id):
    with connect() as c:
        return bool(c.execute('DELETE FROM threads WHERE id=%s AND user_id=%s RETURNING id',(thread_id,user_id)).fetchone())

