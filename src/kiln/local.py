"""Local chat: no chat app needed. `kiln serve` with `chat_platform = "local"` serves a chat page at http://127.0.0.1:<port>/local, for the
person on this machine. Every message on it is addressed to Kiln, as an `@kiln` mention is in Slack. Threads live in the local thread log.

Only this machine may use it: `platforms.build` refuses a non-loopback host, and every POST must name a loopback Host (against DNS
rebinding), carry a JSON content type (a cross-site form cannot) and, when the browser sends an Origin, come from the page itself."""

from __future__ import annotations

import json
import re

from .chat import LoggedAdapter, Message

PATH = "/local"
LOOPBACK = ("127.0.0.1", "localhost", "[::1]")
THREAD = re.compile(r"^[\w-]{1,64}$")
MAX_TEXT = 8000


class LocalAdapter(LoggedAdapter):
    platform = "local"

    def post(self, channel: str, thread: str, text: str) -> None:
        self.record(Message("local", channel, thread, "factory", text, True))

    def threads(self) -> list[dict]:
        """The newest 50 threads, each with its first line as the title."""
        out = []
        for f in sorted(self.log_dir.glob("local-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:50]:
            with open(f) as fh:
                first = fh.readline()
            try:
                title = json.loads(first)["text"]
            except (ValueError, KeyError):
                title = ""
            out.append({"id": f.stem.removeprefix("local-"), "title": re.sub(r"^@kiln\s*", "", title)[:80]})
        return out


def _same_machine(headers: dict) -> bool:
    host = headers.get("host", "")
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    if name not in LOOPBACK:
        return False
    origin = headers.get("origin")
    return origin is None or origin == f"http://{host}"


def make_http(adapter: LocalAdapter, user: str):
    """POST {"thread": id} reads a thread back; with "text" it also sends that message, as `user`."""

    def http(headers: dict, body: bytes):
        if not (_same_machine(headers) and headers.get("content-type", "").startswith("application/json")):
            return 403, b"{}", None
        try:
            req = json.loads(body)
            thread, text = str(req.get("thread", "")), str(req.get("text", "")).strip()[:MAX_TEXT]
        except (ValueError, AttributeError):
            return 400, b"{}", None
        if not THREAD.match(thread):
            return 400, b"{}", None
        rows = [{"user": m.user, "text": m.text, "bot": m.user_is_bot} for m in adapter.history("local", thread)]
        reply = json.dumps({"messages": rows, "threads": adapter.threads()}).encode()
        if not text:
            return 200, reply, None
        if not re.match(r"^\s*<?@(kiln|factory)\b", text, re.I):
            text = f"@kiln {text}"
        return 200, reply, Message("local", "local", thread, user, text, False)

    return http


def page(_query: dict):
    return 200, PAGE.encode(), "text/html; charset=utf-8"


PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kiln</title>
<style>
:root{color-scheme:light dark;--bg:#f6f5f2;--panel:#fff;--ink:#1d1d1b;--mute:#6b6a66;--line:#e3e1dc;--me:#1d1d1b;--meink:#fff;--accent:#c2410c}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--panel:#1d1d1b;--ink:#ecebe7;--mute:#9b9a95;--line:#2e2d2a;--me:#ecebe7;--meink:#141413}}
*{box-sizing:border-box}body{margin:0;height:100vh;display:grid;grid-template-columns:260px 1fr;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
aside{border-right:1px solid var(--line);display:flex;flex-direction:column;min-height:0}
aside header{padding:16px;font-weight:600;display:flex;justify-content:space-between;align-items:center}
aside header b{color:var(--accent)}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:var(--panel);color:var(--ink);border-radius:8px;padding:6px 12px}
button:focus-visible,textarea:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
nav{overflow:auto;padding:0 8px 16px}nav a{display:block;padding:8px 10px;border-radius:8px;color:inherit;text-decoration:none;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis}nav a[aria-current]{background:var(--panel);border:1px solid var(--line)}
main{display:flex;flex-direction:column;min-height:0}
#log{flex:1;overflow:auto;padding:24px;display:flex;flex-direction:column;gap:12px}
.m{max-width:72ch;padding:10px 14px;border-radius:12px;background:var(--panel);border:1px solid var(--line);white-space:pre-wrap;overflow-wrap:anywhere}
.m.me{align-self:flex-end;background:var(--me);color:var(--meink);border-color:var(--me)}
.empty{margin:auto;color:var(--mute);text-align:center;max-width:44ch}
form{display:flex;gap:8px;padding:16px 24px;border-top:1px solid var(--line)}
textarea{flex:1;resize:none;font:inherit;padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:var(--panel);color:var(--ink)}
@media (max-width:700px){body{grid-template-columns:1fr}aside{display:none}}
</style></head><body>
<aside><header><span><b>Kiln</b> chat</span><button type="button" id="new">New</button></header><nav id="threads" aria-label="Threads"></nav></aside>
<main><div id="log" role="log" aria-live="polite"></div>
<form id="f"><label for="t" hidden>Message</label><textarea id="t" rows="2" placeholder="Ask Kiln to fix or build something. Enter sends, Shift+Enter is a new line."></textarea>
<button>Send</button></form></main>
<script>
const $=id=>document.getElementById(id);let thread=location.hash.slice(1)||String(Date.now()),seen=-1;
const esc=s=>s.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function call(text){const r=await fetch('/local',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({thread,text})});
 if(!r.ok)throw new Error(r.status);return r.json()}
function draw(d){$('threads').innerHTML=d.threads.map(t=>`<a href="#${t.id}"${t.id==thread?' aria-current="page"':''}>${esc(t.title||'(empty)')}</a>`).join('');
 if(d.messages.length==seen)return;seen=d.messages.length;
 $('log').innerHTML=d.messages.length?d.messages.map(m=>`<div class="m${m.bot?'':' me'}">${esc(m.text.replace(/^@kiln\\s*/i,''))}</div>`).join('')
  :'<p class="empty">Kiln works in your repositories: plain words go to Claude Code in a sandbox. Ask for a pull request when a change is ready.</p>';
 $('log').scrollTop=1e9}
async function poll(){try{draw(await call(''))}catch(e){}}
$('f').onsubmit=async e=>{e.preventDefault();const text=$('t').value.trim();if(!text)return;$('t').value='';location.hash=thread;
 try{await call(text)}catch(e){$('t').value=text;alert('Kiln is not running here: start it with kiln serve.')}poll()};
$('t').onkeydown=e=>{if(e.key=='Enter'&&!e.shiftKey){e.preventDefault();$('f').requestSubmit()}};
$('new').onclick=()=>{thread=String(Date.now());history.pushState(null,'',location.pathname);seen=-1;poll();$('t').focus()};
addEventListener('hashchange',()=>{thread=location.hash.slice(1)||thread;seen=-1;poll()});
poll();setInterval(poll,2000);$('t').focus();
</script></body></html>
"""
