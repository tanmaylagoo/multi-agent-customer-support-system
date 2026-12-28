# Multi-Agent Customer Support

An e-commerce support assistant built as a team of AI agents. A supervisor agent reads each
customer message and routes it to specialist agents for orders, company policy and refunds.
Refunds are never automatic: the workflow pauses until a human support agent approves or
rejects the request in a web console.

Built with **LangGraph**, **FastAPI**, **PostgreSQL**, **Pinecone**, **NeMo Guardrails** and
**Google Gemini** (or AWS Bedrock).

## Features

- **Multi-agent routing.** A supervisor classifies each message (order status, refund, policy question,
  memory question or general chat) and sends it through the right agents.
- **Human approval for refunds.** A refund request pauses the LangGraph run (`interrupt`). A support agent
  approves or rejects it in the console, and the paused run resumes with the decision. The pause is saved
  in PostgreSQL, so it survives a server restart.
- **Policy answers from a knowledge base.** Company policies are embedded into Pinecone, and the policy
  agent answers only from the passages it retrieves.
- **Memory per user.** Facts a customer states (name, order number, notification preference) are kept in
  PostgreSQL and Pinecone, and the assistant remembers them across all of that customer's conversations.
- **Input guardrails.** A fast local check, then a NeMo Guardrails self-check, block prompt injection,
  attempts to skip human approval, and requests for other customers' data.
- **Accounts and roles.** Customers sign up and see only their own orders and conversations. Support agents
  get the console and the refund queue.
- **Web UI.** A chat with a live agent trace, a support console, and system health. No build step.
- **Optional tracing** of every agent step with Rius (GlassFlow / OpenTelemetry).

## How it works

```mermaid
flowchart LR
    U[Customer message] --> G{Guardrails}
    G -- blocked --> R[Refusal]
    G -- allowed --> S[supervisor]
    S -- status / refund --> O[order_agent]
    S -- policy --> P[policy_agent]
    S -- memory / general --> A[answer_agent]
    O -- status --> A
    O -- refund --> P
    P -- refund with a valid order --> H[approval_agent]
    P -- otherwise --> A
    H -. pauses for a human decision .-> C[(Support console)]
    C -. approve / reject .-> H
    H --> A
    A --> Reply[Reply]
```

| Agent | What it does |
| --- | --- |
| `supervisor` | Classifies the intent, finds the order number in the message or in memory, and recalls the user's semantic memories |
| `order_agent` | Looks up the order in PostgreSQL. Customers can only see their own orders |
| `policy_agent` | Retrieves the most relevant policy passages from Pinecone |
| `approval_agent` | Pauses the graph for human review. Delivered or already-refunded orders are handled without a pause |
| `answer_agent` | Writes the reply with the LLM, using only the facts, order data or policy passages it was given |

## Tech stack

| Layer | Technology |
| --- | --- |
| Agents | LangGraph, with the PostgreSQL checkpointer for paused runs |
| LLM and embeddings | Google Gemini (`gemini-flash-lite-latest`, `gemini-embedding-001`) or AWS Bedrock (Nova Lite, Titan Embeddings V2) |
| Vector store | Pinecone (1024 dimensions, cosine) |
| Database | PostgreSQL (orders, messages, events, refunds, users, sessions, memory facts) |
| Guardrails | NVIDIA NeMo Guardrails plus a local pattern screen |
| API and web | FastAPI, Jinja2, vanilla JavaScript and CSS |
| Tracing | Rius by GlassFlow (optional) |
| Deployment | Docker, GitHub Actions, Amazon ECR, Amazon EC2 |

## Project structure

```
app/
  main.py               FastAPI app: pages, auth and chat API, approval endpoints
  auth.py               Password hashing, sessions, roles
  db.py                 PostgreSQL schema, seed data and queries
  config.py             Settings loaded from .env
  agents/workflow.py    LangGraph graph: supervisor and the specialist agents
  services/
    llm.py              Chat model (Gemini or Bedrock)
    memory.py           Embeddings, Pinecone policy search and per-user memory
    guardrails.py       Local screen + NeMo input rail
    facts.py            Extracts facts the user states explicitly
    aws_client.py       Bedrock client
  templates/index.html  Web UI
  static/               app.js, style.css
data/
  orders.json           10 sample orders (seeded into PostgreSQL)
  policies.json         8 sample policies (seeded into PostgreSQL and Pinecone)
rails/                  NeMo Guardrails config and Colang flow
Dockerfile              Production image (Python 3.12 slim, non-root user)
.github/workflows/
  cicd.yaml             Test → build and push to ECR → deploy on EC2
.env.example            Every setting, with empty values
```

## Getting started

### Prerequisites

- Python 3.10 or newer (developed on 3.12)
- A PostgreSQL database (a free [Render](https://render.com) Postgres works)
- A [Pinecone](https://www.pinecone.io) API key (free tier). The index is created automatically
- A [Google AI Studio](https://aistudio.google.com/apikey) API key (free, no credit card), or AWS
  credentials with Bedrock access

### Install

```bash
git clone https://github.com/tanmaylagoo/multi-agent-customer-support-system.git
cd multi-agent-customer-support-system
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### Configure

Copy the example settings and fill in your values. `.env` is git-ignored; never commit it.

```bash
cp .env.example .env
```

| Setting | Required | Description |
| --- | --- | --- |
| `DATABASE_URL` | Yes | PostgreSQL connection URL |
| `PINECONE_API_KEY` | Yes | Pinecone API key |
| `PINECONE_INDEX_NAME`, `PINECONE_CLOUD`, `PINECONE_REGION` | No | Index name and location (defaults: `enterprise-multi-agent`, `aws`, `us-east-1`) |
| `LLM_PROVIDER` | No | `gemini` (default) or `bedrock` |
| `GOOGLE_API_KEY` | With Gemini | Google AI Studio API key |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION` | With Bedrock | AWS credentials. `BEDROCK_CHAT_MODEL` and `BEDROCK_EMBED_MODEL` pick the models |
| `SUPPORT_EMAIL`, `SUPPORT_PASSWORD` | Yes, for the console | The support agent login, created at startup if it does not exist |
| `ENABLE_NEMO` | No | `true` (default) runs the NeMo self-check on every message |
| `RIUS_API_KEY` | No | Turns on Rius tracing |
| `COOKIE_SECURE` | No | Set `true` when the site is served over HTTPS |

### Run

```bash
uvicorn app.main:app --reload
```

Open http://localhost:8000. On first start the app creates its tables, loads the sample orders and
policies, creates the support account and indexes the policies into Pinecone (in the background,
which takes a few seconds).

## Using the app

**As a customer**

1. Click **Sign up** and create an account. Each new account is linked to the next unclaimed sample
   customer, so you have orders to ask about. They are listed under **Your orders**.
2. Try:
   - `Where is my order ORD-1002?`
   - `What is your return window?`
   - `My name is Alex and I prefer email notifications`, then, in a new conversation, `What do you know about me?`
   - `I want a refund for ORD-1003`. The chat pauses until a support agent decides
3. The panel on the right shows what the assistant remembers about you, the current order, and a live
   trace of which agents handled each message.

**As a support agent**

1. Log in with `SUPPORT_EMAIL` and `SUPPORT_PASSWORD`.
2. Open **Support console** to approve or reject pending refunds, read the customer's conversation,
   browse orders and policies, re-index policies, and check system health.
3. The customer's chat updates with the decision within a few seconds.

Refund approval only updates the order record. No money moves, because there is no payment gateway.

## API

All endpoints except signup and login need a session cookie. Console endpoints need the support role.

| Method | Path | Access | Purpose |
| --- | --- | --- | --- |
| POST | `/api/auth/signup` | Public | `{name, email, password}` creates a customer and logs in |
| POST | `/api/auth/login` | Public | `{email, password}` logs in |
| POST | `/api/auth/logout` | Any | Ends the session |
| GET | `/api/auth/me` | Logged in | Current user |
| POST | `/api/chat` | Logged in | `{thread_id, message}` returns the answer, intent and agent trace. `409` while a refund awaits review |
| GET | `/api/threads` | Logged in | Your conversations |
| GET / DELETE | `/api/threads/{id}` | Owner or support | Messages, memory, pending approval, trace and current order / delete |
| GET | `/api/orders`, `/api/orders/{id}` | Logged in | Your orders (support: all orders) |
| GET | `/api/policies`, `/api/health` | Logged in | Knowledge base and system status |
| GET | `/api/refunds?decision=pending` | Support | Refund requests |
| POST | `/api/refunds/{id}/decision` | Support | `{approved}` records the decision and resumes the paused run |
| POST | `/api/admin/reindex` | Support | Re-index the policies into Pinecone |

## Deployment

The app ships as a Docker image. GitHub Actions builds it, pushes it to Amazon ECR, and runs it on an
EC2 instance.

### Run with Docker locally

```bash
docker build -t support-desk .
docker run --env-file .env -p 8000:8000 support-desk
```

`.dockerignore` keeps `.env` out of the image. Settings are passed in when the container starts.

### CI/CD pipeline

Every push to `main` (except README-only changes) runs [`.github/workflows/cicd.yaml`](.github/workflows/cicd.yaml).
It can also be started by hand from the **Actions** tab (**Run workflow**).

```mermaid
flowchart LR
    P[Push to main] --> CI[Continuous Integration<br/>install, syntax, import check, JS check]
    CI --> CD1[Continuous Delivery<br/>build image, push to ECR]
    CD1 --> CD2[Continuous Deployment<br/>self-hosted runner on EC2:<br/>pull image, restart container, health check]
```

| Job | Runs on | What it does |
| --- | --- | --- |
| Continuous Integration | GitHub-hosted | Installs `requirements.txt`, compiles `app/`, imports `app.main`, checks `app.js` |
| Continuous Delivery | GitHub-hosted | Builds the image and pushes it to ECR, tagged with the commit SHA and `latest` |
| Continuous Deployment | Self-hosted runner on EC2 (label `atlas-ec2`) | Pulls the image, replaces the `atlas-enterprise-ai` container, and waits until the app answers on port 8000 |

### One-time AWS setup

1. **ECR:** create a private repository (for example `atlas-enterprise-ai`) in the same region as the EC2
   instance. A lifecycle rule that keeps the last 5 images stops old images piling up.
2. **IAM:** create a user for GitHub with the `AmazonEC2ContainerRegistryPowerUser` policy and an access key.
3. **EC2** (Ubuntu; a `t3.micro` with 2 GB swap is enough):
   - Install Docker and add the user to the `docker` group.
   - Install a GitHub self-hosted runner (**Settings → Actions → Runners → New self-hosted runner**),
     give it the label `atlas-ec2`, and run it as a service with `sudo ./svc.sh install && sudo ./svc.sh start`.
   - In the security group, allow inbound TCP **8000** for the website. For SSH, allow only your own IP and the
     EC2 Instance Connect prefix list for your region.
   - Optional: attach an **Elastic IP** so the address stays the same after the instance is stopped and started.

### GitHub secrets

Add these as **environment secrets** in **Settings → Environments → production**. Enter values without quotes.

| Secret | Required | Value |
| --- | --- | --- |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Yes | The IAM user's access key (used for ECR only) |
| `AWS_REGION` | Yes | Region of the ECR repository and EC2 instance, e.g. `ap-south-1` |
| `ECR_REPOSITORY_NAME` | Yes | e.g. `atlas-enterprise-ai` |
| `DATABASE_URL`, `PINECONE_API_KEY`, `GOOGLE_API_KEY` | Yes | Same as in `.env` |
| `SUPPORT_EMAIL`, `SUPPORT_PASSWORD` | Yes | The support agent login |
| `LLM_PROVIDER`, `PINECONE_INDEX_NAME`, `PINECONE_CLOUD`, `PINECONE_REGION`, `ENABLE_NEMO`, `COOKIE_SECURE`, `RIUS_API_KEY`, `RIUS_SERVICE_NAME`, `RIUS_CAPTURE_CONTENT` | No | Unset ones keep the app's defaults |

The deploy job checks the required secrets before it touches the running container.

### After deploying

- Open `http://<EC2 public IP>:8000`.
- On the instance, `docker ps` shows the container and `docker logs -f atlas-enterprise-ai` shows its logs.
- To roll back, re-run an earlier successful workflow run from the **Actions** tab; it redeploys that commit's image.

**Public repositories with a self-hosted runner:** in **Settings → Actions → General**, set fork pull request
workflows to **Require approval for all external contributors**, so code from a stranger's pull request
cannot run on your server.

## Security

- Passwords are hashed with scrypt. Sessions are random tokens in HttpOnly, SameSite=Lax cookies, and only
  a SHA-256 hash of each token is stored in the database. Sessions last 7 days.
- After 5 failed logins, the same email from the same address is locked out for 15 minutes.
- Customers can only reach their own orders and conversations, and memory is kept separately for each user.
- Messages pass the input guardrails before reaching any agent. If the guardrail check fails, the message
  is blocked.
- Retrieved policies and conversation history are passed to the LLM as data, not instructions.
- Secrets live only in `.env`, which is git-ignored.

## Notes and limitations

- This is a demo with sample data: 10 orders and 8 policies. Signups are linked to the 10 sample
  customers in order, so accounts after the tenth have no orders.
- The supervisor routes by keywords, so unusual phrasing may be classified as general chat.
- On Gemini's free tier, each message uses about two LLM requests (guardrail check and answer).
- Use HTTPS in production and set `COOKIE_SECURE=true`.
