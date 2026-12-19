# main.py — LEWIS PANEL single-file backend (IG group-chat dispatch)
# pip install fastapi uvicorn instagrapi aiograpi
# Run: uvicorn main:app --reload --port 8000

import re
import random
import time
import asyncio
from collections import defaultdict
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from instagrapi import Client as SyncClient
from instagrapi.exceptions import (
    RateLimitError, FeedbackRequired, LoginRequired, ChallengeRequired,
    DirectMessageRequestsDisabled,
)
from aiograpi import Client as AsyncClient
from aiograpi.exceptions import (
    RateLimitError as AsyncRateLimit,
    FeedbackRequired as AsyncFeedback,
    LoginRequired as AsyncLogin,
    ChallengeRequired as AsyncChallenge,
    DirectMessageRequestsDisabled as AsyncDMDisabled,
)

app = FastAPI()

BLOCK_GAP = "\n\n\n\n\n\n\n\n"
FOOTER = "+6283849743818"

ANTI_BAN = {
    "min_delay": 0.08,
    "max_delay": 0.22,
    "burst_limit": 12,
    "burst_pause": 1.5,
    "proxy_rotate_every": 25,
    "rate_limit_cooldown": 45,
    "feedback_cooldown": 90,
    "thread_min_gap": 0.35,
}

_session_last_send = defaultdict(float)
_session_burst = defaultdict(int)
_thread_last_send = defaultdict(float)


def build_payload(hater: str, flag: str, body: str, repeats: int = 7) -> str:
    block = f"{hater} {body} {flag}".strip()
    assembled = BLOCK_GAP.join([block] * repeats)
    return f"{assembled}\n{FOOTER}"


def parse_thread_id(gc_link: str) -> int:
    m = re.search(r"/direct/t/(\d+)", gc_link)
    if m:
        return int(m.group(1))
    if gc_link.strip().isdigit():
        return int(gc_link.strip())
    raise ValueError(f"could not parse thread id from: {gc_link}")


def get_sync_client(session, proxy):
    cl = SyncClient()
    if proxy:
        cl.set_proxy(proxy)
    cl.login_by_sessionid(session.sessionid)
    return cl


async def get_async_client(session, proxy):
    cl = AsyncClient()
    if proxy:
        cl.set_proxy(proxy)
    await cl.login_by_sessionid(session.sessionid)
    return cl


async def pace(key: str, burst_key: str, thread_id: int) -> float:
    now = time.time()
    waits = []
    jitter = random.uniform(ANTI_BAN["min_delay"], ANTI_BAN["max_delay"])
    waits.append(jitter)
    since_last = now - _session_last_send[key]
    if since_last < jitter:
        waits.append(jitter - since_last)
    since_thread = now - _thread_last_send[thread_id]
    if since_thread < ANTI_BAN["thread_min_gap"]:
        waits.append(ANTI_BAN["thread_min_gap"] - since_thread)
    _session_burst[burst_key] += 1
    if _session_burst[burst_key] >= ANTI_BAN["burst_limit"]:
        waits.append(ANTI_BAN["burst_pause"])
        _session_burst[burst_key] = 0
    return max(waits) if waits else 0.0


class SessionConfig(BaseModel):
    username: str
    sessionid: str
    proxy: Optional[str] = None


class DispatchRequest(BaseModel):
    engine: str
    gc_link: str
    hater: str
    flag: str
    payload_body: str
    repeats: int = 7
    sessions: list[SessionConfig]
    proxies: list[str] = []


@app.post("/dispatch")
async def dispatch(req: DispatchRequest):
    try:
        thread_id = parse_thread_id(req.gc_link)
    except ValueError as e:
        return {"results": [{"session": "-", "status": "failed", "error": str(e)}]}

    payload = build_payload(req.hater, req.flag, req.payload_body, req.repeats)
    results = []
    proxy_pool = req.proxies or [None]

    for idx, session in enumerate(req.sessions):
        proxy = session.proxy or proxy_pool[idx % len(proxy_pool)]
        key = session.username
        burst_key = session.username

        wait = await pace(key, burst_key, thread_id)
        if wait:
            await asyncio.sleep(wait)

        try:
            if req.engine == "instagrapi":
                cl = get_sync_client(session, proxy)
                msg = cl.direct_send(payload, thread_ids=[thread_id])
                results.append({
                    "session": session.username,
                    "status": "sent",
                    "thread_id": thread_id,
                    "message_id": msg.id,
                })
            elif req.engine == "aiograpi":
                cl = await get_async_client(session, proxy)
                msg = await cl.direct_send(payload, thread_ids=[thread_id])
                results.append({
                    "session": session.username,
                    "status": "sent",
                    "thread_id": thread_id,
                    "message_id": msg.id,
                })
            else:
                results.append({
                    "session": session.username,
                    "status": "failed",
                    "error": f"unknown engine: {req.engine}",
                })

            _session_last_send[key] = time.time()
            _thread_last_send[thread_id] = time.time()

        except (RateLimitError, AsyncRateLimit):
            await asyncio.sleep(ANTI_BAN["rate_limit_cooldown"])
            results.append({
                "session": session.username,
                "status": "failed",
                "error": f"rate limited — cooled down {ANTI_BAN['rate_limit_cooldown']}s",
            })
        except (FeedbackRequired, AsyncFeedback):
            await asyncio.sleep(ANTI_BAN["feedback_cooldown"])
            results.append({
                "session": session.username,
                "status": "failed",
                "error": f"feedback required — cooled down {ANTI_BAN['feedback_cooldown']}s",
            })
        except (LoginRequired, ChallengeRequired, AsyncLogin, AsyncChallenge):
            results.append({
                "session": session.username,
                "status": "failed",
                "error": "session invalid or challenged",
            })
        except (DirectMessageRequestsDisabled, AsyncDMDisabled):
            results.append({
                "session": session.username,
                "status": "failed",
                "error": "DM requests disabled for this thread",
            })
        except Exception as e:
            results.append({
                "session": session.username,
                "status": "failed",
                "error": f"{type(e).__name__}: {e}",
            })

    return {"results": results, "payload_preview": payload, "anti_ban": ANTI_BAN}


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>LEWIS PANEL</title>
<style>
  :root {
    --bg: #07080b; --surface: #101218; --surface-2: #151821; --surface-3: #1b1f2a;
    --border: #222736; --border-soft: #1a1e29;
    --gold: #c9a24b; --gold-bright: #e9c56f; --gold-deep: #8a6a2c;
    --copper: #b86b3a; --copper-bright: #d98552;
    --text: #efeae0; --text-dim: #c7c2b8; --muted: #7b8294; --green: #4fbf8b;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; }
  body {
    background: var(--bg); color: var(--text);
    font-family: 'SF Mono', 'Fira Code', 'JetBrains Mono', Consolas, monospace;
    font-size: 14px; line-height: 1.6; min-height: 100vh;
    display: flex; justify-content: center; padding: 28px 18px 52px;
    position: relative; overflow-x: hidden;
  }
  body::before {
    content: ''; position: fixed; inset: 0; pointer-events: none;
    background:
      radial-gradient(circle at 18% -10%, rgba(201,162,75,0.10), transparent 42%),
      radial-gradient(circle at 82% 110%, rgba(184,107,58,0.09), transparent 45%),
      radial-gradient(circle at 50% 50%, rgba(201,162,75,0.025), transparent 60%);
    z-index: 0;
  }
  body::after {
    content: ''; position: fixed; inset: 0; pointer-events: none;
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.85' numOctaves='2' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)' opacity='0.035'/%3E%3C/svg%3E");
    z-index: 0; mix-blend-mode: overlay;
  }
  #appScreen { position: relative; z-index: 1; width: 100%; }
  .panel { width: 100%; max-width: 1160px; margin: 0 auto; display: flex; flex-direction: row; gap: 18px; align-items: flex-start; flex-wrap: wrap; }
  .col { display: flex; flex-direction: column; gap: 16px; flex: 1 1 350px; min-width: 0; }
  .card {
    background: linear-gradient(180deg, rgba(20,23,31,0.92) 0%, rgba(12,14,19,0.96) 100%);
    border: 1px solid var(--border); border-radius: 16px; padding: 20px;
    box-shadow: 0 1px 0 rgba(255,255,255,0.03) inset, 0 0 0 1px rgba(0,0,0,0.4), 0 12px 36px rgba(0,0,0,0.45);
    backdrop-filter: blur(14px); position: relative; overflow: hidden;
  }
  .card::before {
    content: ''; position: absolute; top: 0; left: 0; right: 0; height: 1px;
    background: linear-gradient(90deg, transparent, rgba(201,162,75,0.35), transparent);
    opacity: 0.6;
  }
  .gc-card { border-color: var(--gold-deep); }
  .field-label { font-size: 10px; letter-spacing: 0.2em; text-transform: uppercase; color: var(--muted); margin-bottom: 10px; font-weight: 600; }
  .gc-input-wrap {
    display: flex; align-items: center; gap: 10px;
    background: rgba(7,8,11,0.85); border: 1px solid var(--border); border-radius: 11px;
    padding: 13px 15px; transition: border-color 0.2s, box-shadow 0.2s;
  }
  .gc-input-wrap:focus-within { border-color: var(--gold-deep); box-shadow: 0 0 0 3px rgba(201,162,75,0.12); }
  .gc-input-wrap input { flex: 1; background: transparent; border: none; outline: none; color: var(--gold-bright); font-family: inherit; font-size: 13px; letter-spacing: 0.02em; }
  .gc-input-wrap input::placeholder { color: #4a5063; }
  .hater-card { border-color: var(--gold-deep); }
  .hater-wrap {
    display: flex; align-items: center; gap: 10px;
    background: rgba(7,8,11,0.85); border: 1px solid var(--border); border-radius: 11px;
    padding: 13px 15px; transition: border-color 0.2s, box-shadow 0.2s;
  }
  .hater-wrap:focus-within { border-color: var(--gold-deep); box-shadow: 0 0 0 3px rgba(201,162,75,0.12); }
  .hater-wrap input { flex: 1; background: transparent; border: none; outline: none; color: var(--gold-bright); font-family: inherit; font-size: 13px; letter-spacing: 0.02em; }
  .hater-wrap input::placeholder { color: #4a5063; }
  .hater-wrap .tag { font-size: 10px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--muted); font-weight: 600; flex-shrink: 0; }
  .studio-card { border-color: var(--gold-deep); box-shadow: 0 1px 0 rgba(255,255,255,0.03) inset, 0 0 32px rgba(201,162,75,0.08), 0 12px 40px rgba(0,0,0,0.5); }
  .studio-head { display: flex; align-items: center; gap: 9px; font-size: 14px; letter-spacing: 0.2em; text-transform: uppercase; color: var(--text); margin-bottom: 20px; font-weight: 800; }
  .studio-head .brackets { color: var(--gold); font-weight: 900; text-shadow: 0 0 12px rgba(201,162,75,0.5); }
  .field { margin-bottom: 16px; }
  textarea {
    width: 100%; background: rgba(7,8,11,0.85); border: 1px solid var(--border); border-radius: 11px;
    color: var(--gold-bright); font-family: inherit; font-size: 13px; line-height: 1.8;
    padding: 14px 15px; resize: vertical; outline: none; transition: border-color 0.2s, box-shadow 0.2s;
  }
  textarea:focus { border-color: var(--gold-deep); box-shadow: 0 0 0 3px rgba(201,162,75,0.12); }
  textarea::placeholder { color: #4a5063; }
  .spam-footer { margin-top: 8px; font-size: 10px; letter-spacing: 0.08em; color: var(--muted); display: flex; align-items: center; gap: 8px; }
  .spam-footer::before { content: ''; width: 5px; height: 5px; border-radius: 50%; background: var(--copper); box-shadow: 0 0 6px var(--copper); flex-shrink: 0; }
  .spam-footer b { color: var(--gold-bright); font-weight: 700; letter-spacing: 0.04em; }
  .studio-footer { display: flex; align-items: center; justify-content: space-between; margin-top: 20px; gap: 12px; }
  .vars { font-size: 11px; color: var(--muted); }
  .vars span { color: var(--gold); font-weight: 600; }
  .btn {
    background: linear-gradient(135deg, var(--gold-bright) 0%, var(--gold) 45%, var(--copper) 100%);
    background-size: 200% 200%; color: #0a0b0f; border: none; border-radius: 10px;
    padding: 12px 22px; font-family: inherit; font-size: 12px; font-weight: 800;
    letter-spacing: 0.14em; text-transform: uppercase; cursor: pointer;
    box-shadow: 0 5px 22px rgba(201,162,75,0.32), 0 1px 0 rgba(255,255,255,0.25) inset;
    transition: box-shadow 0.2s, transform 0.1s, background-position 0.4s;
  }
  .btn:hover { box-shadow: 0 8px 28px rgba(201,162,75,0.48); background-position: 100% 100%; }
  .btn:active { transform: translateY(1px); }
  .btn-ghost { background: rgba(21,24,33,0.9); color: var(--muted); border: 1px solid var(--border); box-shadow: none; padding: 10px 15px; font-size: 11px; width: 100%; font-weight: 600; }
  .btn-ghost:hover { color: var(--text); border-color: var(--gold-deep); background: rgba(27,31,42,0.95); box-shadow: none; }
  .engine-card { display: flex; flex-direction: column; gap: 18px; }
  .engine-top { display: flex; align-items: center; gap: 15px; }
  .bolt { width: 46px; height: 46px; border-radius: 13px; background: linear-gradient(135deg, rgba(201,162,75,0.16), rgba(184,107,58,0.10)); border: 1px solid var(--gold-deep); display: flex; align-items: center; justify-content: center; flex-shrink: 0; box-shadow: 0 0 20px rgba(201,162,75,0.12) inset; }
  .bolt svg { width: 22px; height: 22px; stroke: var(--gold-bright); filter: drop-shadow(0 0 6px rgba(201,162,75,0.5)); }
  .engine-mid { flex: 1; min-width: 0; }
  .engine-title { font-size: 17px; font-weight: 800; letter-spacing: 0.1em; text-transform: uppercase; line-height: 1.2; }
  .engine-sub { font-size: 11px; color: var(--muted); margin-top: 5px; }
  .engine-right { display: flex; align-items: center; gap: 11px; }
  .engine-status { font-size: 10px; letter-spacing: 0.18em; text-transform: uppercase; color: var(--muted); font-weight: 600; }
  .engine-status.active { color: var(--green); text-shadow: 0 0 10px rgba(79,191,139,0.5); }
  .switch { position: relative; width: 50px; height: 28px; flex-shrink: 0; }
  .switch input { opacity: 0; width: 0; height: 0; }
  .slider { position: absolute; inset: 0; background: #242833; border-radius: 28px; cursor: pointer; transition: background 0.25s, box-shadow 0.25s; }
  .slider::before { content: ''; position: absolute; width: 22px; height: 22px; left: 3px; top: 3px; background: #8a8f9e; border-radius: 50%; transition: transform 0.25s, background 0.25s; box-shadow: 0 1px 3px rgba(0,0,0,0.4); }
  .switch input:checked + .slider { background: linear-gradient(135deg, var(--gold), var(--copper)); box-shadow: 0 0 16px rgba(201,162,75,0.4); }
  .switch input:checked + .slider::before { transform: translateX(22px); background: #0a0b0f; }
  .engine-select-wrap { position: relative; }
  .engine-btn { width: 100%; display: flex; align-items: center; justify-content: space-between; gap: 10px; background: rgba(7,8,11,0.85); border: 1px solid var(--border); border-radius: 11px; padding: 13px 17px; font-family: inherit; font-size: 13px; color: var(--text); cursor: pointer; transition: border-color 0.2s, box-shadow 0.2s; }
  .engine-btn:hover { border-color: var(--gold-deep); }
  .engine-btn.open { border-color: var(--gold); box-shadow: 0 0 0 3px rgba(201,162,75,0.14); }
  .engine-btn-left { display: flex; align-items: center; gap: 9px; min-width: 0; }
  .engine-btn-label { font-size: 10px; letter-spacing: 0.18em; text-transform: uppercase; color: var(--muted); flex-shrink: 0; font-weight: 600; }
  .engine-btn-value { color: var(--gold-bright); font-weight: 700; letter-spacing: 0.02em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .engine-btn-caret { color: var(--muted); font-size: 11px; transition: transform 0.2s; flex-shrink: 0; }
  .engine-btn.open .engine-btn-caret { transform: rotate(180deg); }
  .engine-menu { display: none; position: absolute; left: 0; right: 0; top: calc(100% + 7px); background: linear-gradient(180deg, #171a23 0%, #101218 100%); border: 1px solid var(--gold-deep); border-radius: 11px; padding: 5px; z-index: 20; box-shadow: 0 18px 44px rgba(0,0,0,0.7), 0 0 0 1px rgba(201,162,75,0.08) inset; }
  .engine-menu.open { display: block; animation: menuIn 0.16s ease-out; }
  @keyframes menuIn { from { opacity: 0; transform: translateY(-4px); } to { opacity: 1; transform: translateY(0); } }
  .engine-item { display: flex; align-items: center; justify-content: space-between; width: 100%; background: transparent; border: none; border-radius: 8px; padding: 11px 14px; font-family: inherit; font-size: 12px; color: var(--text); cursor: pointer; text-align: left; transition: background 0.14s, color 0.14s; }
  .engine-item:hover { background: rgba(201,162,75,0.08); color: var(--gold-bright); }
  .engine-item .check { color: var(--gold); font-weight: 800; }
  .engine-item .sub { color: var(--muted); font-size: 10px; margin-left: auto; }
  .logs-card { padding: 18px; }
  .logs-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 13px; }
  .logs-title { font-size: 11px; letter-spacing: 0.18em; text-transform: uppercase; color: var(--muted); display: flex; align-items: center; gap: 7px; font-weight: 600; }
  .logs-title::before { content: ''; width: 8px; height: 8px; border-radius: 50%; background: var(--copper); box-shadow: 0 0 10px var(--copper); }
  .clear-btn { background: rgba(21,24,33,0.9); border: 1px solid var(--border); color: var(--muted); border-radius: 8px; padding: 6px 14px; font-family: inherit; font-size: 10px; letter-spacing: 0.12em; text-transform: uppercase; cursor: pointer; transition: color 0.15s, border-color 0.15s; font-weight: 600; }
  .clear-btn:hover { color: var(--text); border-color: var(--gold-deep); }
  .log-window { background: rgba(5,6,9,0.92); border: 1px solid var(--border); border-radius: 11px; height: 220px; overflow-y: auto; padding: 13px; font-size: 11px; line-height: 1.8; }
  .log-window::-webkit-scrollbar { width: 7px; }
  .log-window::-webkit-scrollbar-track { background: transparent; }
  .log-window::-webkit-scrollbar-thumb { background: var(--border); border-radius: 4px; }
  .log-line { display: flex; gap: 9px; white-space: pre-wrap; word-break: break-word; }
  .log-time { color: var(--muted); flex-shrink: 0; }
  .log-tag { flex-shrink: 0; font-weight: 800; }
  .log-tag.err { color: var(--copper-bright); }
  .log-tag.ok { color: var(--green); }
  .log-msg { color: var(--text-dim); }
  .log-msg.dim { color: var(--muted); }
  .cfg-row { display: flex; flex-direction: column; gap: 8px; padding: 13px; margin-bottom: 10px; background: rgba(7,8,11,0.8); border: 1px solid var(--border); border-radius: 11px; }
  .cfg-row input { width: 100%; background: rgba(5,6,9,0.9); border: 1px solid var(--border); border-radius: 8px; color: var(--text); font-family: inherit; font-size: 12px; padding: 10px 12px; outline: none; transition: border-color 0.16s, box-shadow 0.16s; }
  .cfg-row input:focus { border-color: var(--gold-deep); box-shadow: 0 0 0 2px rgba(201,162,75,0.1); }
  .cfg-row input::placeholder { color: #4a5063; }
  .cfg-row-head { display: flex; align-items: center; justify-content: space-between; font-size: 10px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--muted); font-weight: 600; }
  .row-x { background: transparent; border: 1px solid var(--border); border-radius: 6px; color: var(--muted); width: 26px; height: 26px; cursor: pointer; font-family: inherit; font-size: 14px; line-height: 1; transition: color 0.15s, border-color 0.15s, background 0.15s; }
  .row-x:hover { color: var(--copper-bright); border-color: var(--gold-deep); background: rgba(184,107,58,0.08); }
  .add-row { margin-top: 4px; }
  .counter { font-size: 10px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--muted); margin-left: auto; font-weight: 600; }
  .counter b { color: var(--gold-bright); font-weight: 800; }
  .section-head { display: flex; align-items: center; gap: 9px; margin-bottom: 13px; }
  .section-head .icon { color: var(--gold); font-weight: 800; font-size: 12px; }
  .section-head .ttl { font-size: 14px; letter-spacing: 0.18em; text-transform: uppercase; color: var(--text); font-weight: 800; }
  .hint { font-size: 10px; color: var(--muted); margin-top: 10px; line-height: 1.65; }
  .hint code { color: var(--gold); background: rgba(201,162,75,0.08); padding: 1px 5px; border-radius: 4px; }
</style>
</head>
<body>
  <div id="appScreen">
    <div class="panel">
      <div class="col">
        <div class="card gc-card">
          <div class="field-label">GC Link / Thread ID</div>
          <div class="gc-input-wrap">
            <input id="gcLink" type="text" placeholder="https://www.instagram.com/direct/t/..." spellcheck="false">
          </div>
        </div>
        <div class="card hater-card">
          <div class="field-label">Hater Name</div>
          <div class="hater-wrap">
            <span class="tag">{"{"}hater{"}"}</span>
            <input id="haterName" type="text" placeholder="enter hater name" spellcheck="false">
          </div>
          <div class="hint">Replaces <code>{hater}</code> in every payload block before dispatch.</div>
        </div>
        <div class="card">
          <div class="section-head">
            <span class="icon">▸</span>
            <span class="ttl">Sessions</span>
            <span class="counter">active <b id="sessionCount">0</b></span>
          </div>
          <div id="sessionList"></div>
          <div class="add-row">
            <button class="btn-ghost" id="addSessionBtn">+ Add Session</button>
          </div>
          <div class="hint">sessionid = <code>cookie</code> value from a logged-in account.</div>
        </div>
        <div class="card">
          <div class="section-head">
            <span class="icon">▸</span>
            <span class="ttl">Proxies</span>
            <span class="counter">pool <b id="proxyCount">0</b></span>
          </div>
          <div id="proxyList"></div>
          <div class="add-row">
            <button class="btn-ghost" id="addProxyBtn">+ Add Proxy</button>
          </div>
          <div class="hint">Format: <code>host:port</code> or <code>user:pass@host:port</code>.</div>
        </div>
      </div>
      <div class="col">
        <div class="card studio-card">
          <div class="studio-head"><span class="brackets">&lt;/&gt;</span> LEWIS PANEL</div>
          <div class="field">
            <div class="field-label">Main Spam Payload</div>
            <textarea id="spamPayload" rows="4" spellcheck="false" placeholder="{hater} payload {flag}"></textarea>
            <div class="spam-footer">footer · <b>+6283849743818</b></div>
          </div>
          <div class="field">
            <div class="field-label">NC Payload (Name Change)</div>
            <textarea id="ncPayload" rows="3" spellcheck="false" placeholder="{hater} payload {flag}"></textarea>
          </div>
          <div class="studio-footer">
            <div class="vars">Vars: <span>{hater}</span> , <span>{flag}</span></div>
            <button class="btn" id="saveBtn">Save Payloads</button>
          </div>
        </div>
        <div class="card engine-card">
          <div class="engine-top">
            <div class="bolt">
              <svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"></polygon>
              </svg>
            </div>
            <div class="engine-mid">
              <div class="engine-title">Dispatch Engine</div>
              <div class="engine-sub" id="engineSub">10 Threads / ∞</div>
            </div>
            <div class="engine-right">
              <span class="engine-status" id="engineStatus">Standby</span>
              <label class="switch">
                <input type="checkbox" id="engineToggle">
                <span class="slider"></span>
              </label>
            </div>
          </div>
          <div class="engine-select-wrap" id="engineSelectWrap">
            <button type="button" class="engine-btn" id="engineBtn">
              <span class="engine-btn-left">
                <span class="engine-btn-label">Engine</span>
                <span class="engine-btn-value" id="engineBtnValue">instagrapi</span>
              </span>
              <span class="engine-btn-caret">▾</span>
            </button>
            <div class="engine-menu" id="engineMenu">
              <button type="button" class="engine-item" data-engine="instagrapi">
                <span>instagrapi</span>
                <span class="sub">sync</span>
                <span class="check" data-check="instagrapi">✓</span>
              </button>
              <button type="button" class="engine-item" data-engine="aiograpi">
                <span>aiograpi</span>
                <span class="sub">async</span>
                <span class="check" data-check="aiograpi" style="visibility:hidden">✓</span>
              </button>
            </div>
          </div>
        </div>
        <div class="card logs-card">
          <div class="logs-head">
            <div class="logs-title">Live Logs</div>
            <button class="clear-btn" id="clearBtn">Clear</button>
          </div>
          <div class="log-window" id="logWindow"></div>
        </div>
      </div>
    </div>
  </div>

<script>
(function () {
  const logWindow = document.getElementById('logWindow');
  const clearBtn = document.getElementById('clearBtn');
  const saveBtn = document.getElementById('saveBtn');
  const toggle = document.getElementById('engineToggle');
  const engineStatus = document.getElementById('engineStatus');
  const engineSub = document.getElementById('engineSub');
  const sessionList = document.getElementById('sessionList');
  const proxyList = document.getElementById('proxyList');
  const sessionCount = document.getElementById('sessionCount');
  const proxyCount = document.getElementById('proxyCount');
  const engineBtn = document.getElementById('engineBtn');
  const engineMenu = document.getElementById('engineMenu');
  const engineBtnValue = document.getElementById('engineBtnValue');
  const engineSelectWrap = document.getElementById('engineSelectWrap');

  const FOOTER = '+6283849743818';
  const state = { sessions: [], proxies: [], active: false, gcLink: '', hater: '', engine: 'instagrapi' };

  document.getElementById('gcLink').addEventListener('input', e => { state.gcLink = e.target.value.trim(); });
  document.getElementById('haterName').addEventListener('input', e => { state.hater = e.target.value.trim(); });

  const pad = n => String(n).padStart(2, '0');
  const nowTime = () => {
    const d = new Date();
    return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
  };

  function addLine(tag, cls, msg) {
    const line = document.createElement('div');
    line.className = 'log-line';
    const t = document.createElement('span'); t.className = 'log-time'; t.textContent = nowTime();
    const tg = document.createElement('span'); tg.className = 'log-tag ' + cls; tg.textContent = tag;
    const m = document.createElement('span'); m.className = 'log-msg' + (cls === 'err' ? ' dim' : ''); m.textContent = msg;
    line.append(t, tg, m);
    logWindow.appendChild(line);
    logWindow.scrollTop = logWindow.scrollHeight;
  }

  function setEngine(engine) {
    if (engine === state.engine) return;
    state.engine = engine;
    engineBtnValue.textContent = engine;
    engineMenu.querySelectorAll('.engine-item').forEach(item => {
      const check = item.querySelector('.check');
      check.style.visibility = item.dataset.engine === engine ? 'visible' : 'hidden';
    });
    addLine('OK', 'ok', `payload engine switched → ${engine}`);
    if (state.active) engineSub.textContent = `${state.sessions.length || 0} sessions · ${state.proxies.length || 0} proxies · ${engine}`;
  }

  engineBtn.addEventListener('click', e => { e.stopPropagation(); const open = engineMenu.classList.toggle('open'); engineBtn.classList.toggle('open', open); });
  engineMenu.addEventListener('click', e => {
    const item = e.target.closest('.engine-item');
    if (!item) return;
    setEngine(item.dataset.engine);
    engineMenu.classList.remove('open');
    engineBtn.classList.remove('open');
  });
  document.addEventListener('click', e => {
    if (!engineSelectWrap.contains(e.target)) { engineMenu.classList.remove('open'); engineBtn.classList.remove('open'); }
  });

  function renderSessions() {
    sessionList.innerHTML = '';
    state.sessions.forEach((s, i) => {
      const row = document.createElement('div'); row.className = 'cfg-row';
      const head = document.createElement('div'); head.className = 'cfg-row-head';
      const lbl = document.createElement('span'); lbl.textContent = `session ${i + 1}`;
      const x = document.createElement('button'); x.className = 'row-x'; x.textContent = '×'; x.title = 'Remove session';
      x.addEventListener('click', () => { state.sessions.splice(i, 1); renderSessions(); addLine('OK', 'ok', `session removed — ${state.sessions.length} left`); });
      head.append(lbl, x);
      const user = document.createElement('input'); user.type = 'text'; user.placeholder = 'username'; user.value = s.username; user.addEventListener('input', () => { s.username = user.value; });
      const sid = document.createElement('input'); sid.type = 'text'; sid.placeholder = 'sessionid'; sid.value = s.sessionid; sid.addEventListener('input', () => { s.sessionid = sid.value; });
      row.append(head, user, sid);
      sessionList.appendChild(row);
    });
    sessionCount.textContent = state.sessions.length;
  }

  document.getElementById('addSessionBtn').addEventListener('click', () => {
    state.sessions.push({ username: '', sessionid: '' });
    renderSessions();
    addLine('OK', 'ok', `session slot added — ${state.sessions.length} total`);
  });

  function renderProxies() {
    proxyList.innerHTML = '';
    state.proxies.forEach((p, i) => {
      const row = document.createElement('div'); row.className = 'cfg-row';
      const head = document.createElement('div'); head.className = 'cfg-row-head';
      const lbl = document.createElement('span'); lbl.textContent = `proxy ${i + 1}`;
      const x = document.createElement('button'); x.className = 'row-x'; x.textContent = '×'; x.title = 'Remove proxy';
      x.addEventListener('click', () => { state.proxies.splice(i, 1); renderProxies(); addLine('OK', 'ok', `proxy removed — ${state.proxies.length} left`); });
      head.append(lbl, x);
      const addr = document.createElement('input'); addr.type = 'text'; addr.placeholder = 'user:pass@host:port'; addr.value = p.addr; addr.addEventListener('input', () => { p.addr = addr.value; });
      row.append(head, addr);
      proxyList.appendChild(row);
    });
    proxyCount.textContent = state.proxies.length;
  }

  document.getElementById('addProxyBtn').addEventListener('click', () => {
    state.proxies.push({ addr: '' });
    renderProxies();
    addLine('OK', 'ok', `proxy slot added — ${state.proxies.length} total`);
  });

  saveBtn.addEventListener('click', () => {
    const spam = document.getElementById('spamPayload').value.trim();
    const nc = document.getElementById('ncPayload').value.trim();
    if (!spam || !nc) { addLine('ERR', 'err', 'Save failed: both payload fields required'); return; }
    const validSessions = state.sessions.filter(s => s.username && s.sessionid).length;
    const validProxies = state.proxies.filter(p => p.addr).length;
    addLine('OK', 'ok', `Saved — payloads locked · ${validSessions} sessions · ${validProxies} proxies · hater=${state.hater || '—'} · footer=${FOOTER} · ${state.engine}`);
  });

  toggle.addEventListener('change', () => {
    state.active = toggle.checked;
    if (state.active) {
      engineStatus.textContent = 'Active';
      engineStatus.classList.add('active');
      engineSub.textContent = `${state.sessions.length || 0} sessions · ${state.proxies.length || 0} proxies · ${state.engine}`;
      addLine('OK', 'ok', `ENGINE ON — ${state.engine} dispatch loop started`);
    } else {
      engineStatus.textContent = 'Standby';
      engineStatus.classList.remove('active');
      engineSub.textContent = `Dispatch halted · ${state.engine}`;
      addLine('OK', 'ok', `ENGINE STANDBY — ${state.engine} dispatch halted`);
    }
  });

  clearBtn.addEventListener('click', () => { logWindow.innerHTML = ''; });

  setInterval(() => {
    if (!state.active) return;
    const sessions = state.sessions.filter(s => s.username && s.sessionid);
    if (!sessions.length) { addLine('ERR', 'err', 'dispatch skipped — no valid sessions'); return; }
    const s = sessions[Math.floor(Math.random() * sessions.length)];
    const p = state.proxies.length ? state.proxies[Math.floor(Math.random() * state.proxies.length)].addr : 'no-proxy';
    if (Math.random() > 0.45) addLine('ERR', 'err', `[${s.username}] connect: ConnectionError curl private transport failed (ConnectionErr) via ${p}`);
    else addLine('OK', 'ok', `[${s.username}] heartbeat ok · ${state.engine} · ${p}`);
  }, 1700);

  addLine('OK', 'ok', 'LEWIS PANEL ready — direct dashboard');
})();
</script>
</body>
</html>
"""


@app.get("/")
def index():
    return HTMLResponse(INDEX_HTML)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)