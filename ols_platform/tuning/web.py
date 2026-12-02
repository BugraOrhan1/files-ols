"""OLS Tuner in the browser of another PC, served by the app on this PC.

All work happens here: the library, recognition, tuning and the checksum
rules of this PC are used; the other PC only uploads an original and downloads
the tuned BIN. Nothing of the library leaves this PC.

The server listens only on this PC itself (127.0.0.1) and on its Tailscale
address (100.64.0.0/10, the private VPN between the user's own devices). It
never listens on the local network or the internet, and refuses any other
client address as well. Checksum rules can only be recorded in the app itself.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from .ols_versions import profile_label

PORT = 8765
MAX_UPLOAD = 32 * 1024 * 1024
SESSION_SECONDS = 4 * 3600
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
LOCAL = ipaddress.ip_network("127.0.0.0/8")


def tailscale_addresses() -> list[str]:
    """This PC's Tailscale IPv4 addresses (none when Tailscale is not running)."""

    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    try:  # the Tailscale command line, when installed: also finds the address when the host name does not
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        found.update(line.strip() for line in out.stdout.splitlines() if line.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    out = []
    for text in sorted(found):
        try:
            if ipaddress.ip_address(text) in TAILSCALE:
                out.append(text)
        except ValueError:
            continue
    return out


def allowed_client(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip in LOCAL or ip in TAILSCALE


class TuneService:
    """What the web page can do; the app hands in its own library and settings."""

    def __init__(self, store, package: Callable[[], Any], options: Callable[[str], dict],
                 output_dir: Callable[[], Path], log=None, stats: Callable[[], dict] = dict,
                 damos: Callable[[], list] = list) -> None:
        self.store = store
        self.package = package
        self.options = options
        self.output_dir = output_dir
        self.log = log
        self.stats = stats
        self.damos = damos
        self.sessions: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()  # one tune at a time: the library is large
        self.uploads = Path(store.root) / "web_uploads"

    # ----- sessions -------------------------------------------------------
    def _session(self, token: str) -> dict[str, Any]:
        now = time.time()
        for key in [k for k, s in self.sessions.items() if now - s["at"] > SESSION_SECONDS]:
            self.sessions.pop(key, None)
        session = self.sessions.get(token)
        if session is None:
            raise LookupError("Deze sessie is verlopen. Open het bestand opnieuw.")
        session["at"] = now
        return session

    def recognise(self, name: str, data: bytes) -> dict[str, Any]:
        from .app import test_choices, unknown_file_choices, version_choices
        from .exact import known_versions
        from .generate import GenerationRejected, available_profiles

        package = self.package()
        if package is None:
            raise LookupError("De bibliotheek is op de server-pc nog niet geladen.")
        safe = "".join(ch if ch.isalnum() or ch in " ._-()" else "_" for ch in Path(name).name)[:120] or "origineel.bin"
        sha = hashlib.sha256(data).hexdigest()
        self.uploads.mkdir(parents=True, exist_ok=True)
        path = self.uploads / f"{sha[:16]}_{safe}"
        if not path.exists():
            path.write_bytes(data)
        opts = self.options(safe)
        notice = None
        with self.lock:
            try:
                family, variant, profiles = available_profiles(data, package, opts["hint"], opts["min_similarity"],
                                                               opts["family_floor"])
                versions = known_versions(data, package)
            except GenerationRejected as exc:
                if not unknown_file_choices(exc):
                    raise LookupError(exc.message) from exc
                # nothing of this car in the library: TEST choices only (the widest search, or why not)
                family, profiles, versions, notice = None, [], [], exc.message
        choices = [{"profile": p, "label": profile_label(p)} for p in profiles]
        choices += [{"profile": p, "label": label} for label, p in version_choices(versions).items()]
        choices += [{"profile": p, "label": profile_label(p) + " (TEST)"} for p in test_choices(profiles)]
        token = secrets.token_urlsafe(18)
        self.sessions[token] = {"path": path, "name": safe, "at": time.time(), "versions": {}}
        return {"token": token, "name": safe, "size": len(data), "choices": choices,
                "ecu": (family or {}).get("ecu_type") or (family or {}).get("family_key") or "onbekend",
                "default": "stage1" if "stage1" in profiles else (profiles or [choices[0]["profile"]])[0],
                "notice": notice}

    def _prepare(self, session: dict[str, Any], profile: str, level: int, avoid=None):
        from .generate import generate
        from .ols_versions import split_strength
        from .strength import pop_factor

        package = self.package()
        if package is None:
            raise LookupError("De bibliotheek is op de server-pc nog niet geladen.")
        pops = split_strength(profile.partition("@")[0])[0] == "pop_bang"
        factor = pop_factor(level) if pops else 1.0
        data = session["path"].read_bytes()
        with self.lock:
            result = generate(data, profile, package, self.store.contracts(), avoid=avoid,
                              strength=None if factor == 1 else factor, test=not avoid,
                              **self.options(session["name"]))
        return result, pops, factor, data

    def _answer(self, session: dict[str, Any], result, pops: bool, factor: float, data: bytes,
                version: int) -> dict[str, Any]:
        from .app import result_lines
        from .strength import strength_label

        session["result"], session["version"] = result, version
        ready = result.integrity["ready_for_use"]
        label = f"Versie {version} – " if version > 1 else ""
        title = label + ("TEST – eerst op de auto testen" if result.evidence_level == "TEST" else
                         "Klaar om te maken" if ready else "Checksum nog niet vastgelegd")
        lines = result_lines(result, data, session["path"], self.stats(), self.damos())
        if not ready:
            lines.append("De checksumregel voor deze ECU is nog niet vastgelegd. Leg die vast in de app op de "
                         "server-pc ('Checksum vastleggen…'); daarna kan de BIN hier gemaakt worden.")
        return {"ok": True, "ready": ready, "title": title, "text": "\n".join(lines), "pops": pops,
                "strength": strength_label(factor), "evidence": result.evidence_level,
                "areas": len(result.changes), "version": version}

    def tune(self, token: str, profile: str, level: int) -> dict[str, Any]:
        from .app import versions_avoid
        from .generate import GenerationRejected
        from .ols_versions import split_strength
        from .strength import pop_factor, strength_label

        session = self._session(token)
        try:
            result, pops, factor, data = self._prepare(session, profile, level)
        except GenerationRejected as exc:
            session.pop("result", None)
            pops = split_strength(profile.partition("@")[0])[0] == "pop_bang"
            return {"ok": False, "title": "Dit bestand kan niet getuned worden", "text": exc.message,
                    "pops": pops, "strength": strength_label(pop_factor(level) if pops else 1.0)}
        session["versions"][(profile, factor)] = {"avoid": versions_avoid(result), "count": 1}
        return self._answer(session, result, pops, factor, data, 1)

    def new_version(self, token: str, profile: str, level: int) -> dict[str, Any]:
        """Another real tune from the library (another example) when version 1 does not work on the car."""

        from .app import new_version_note, versions_avoid
        from .generate import GenerationRejected
        from .ols_versions import split_strength
        from .strength import pop_factor

        session = self._session(token)
        if session.get("result") is None:
            raise LookupError("Kies eerst een tuning.")
        pops = split_strength(profile.partition("@")[0])[0] == "pop_bang"
        factor = pop_factor(level) if pops else 1.0
        record = session["versions"].setdefault((profile, factor), {
            "avoid": versions_avoid(session["result"]), "count": 1})
        number = record["count"] + 1
        try:
            result, pops, factor, data = self._prepare(session, profile, level, frozenset(record["avoid"]))
        except GenerationRejected as exc:
            if exc.code == "no_other_version":
                return {"ok": False, "keep": True, "title": f"Geen versie {number}",
                        "text": f"{exc.message}\nVersie {record['count']} blijft gekozen."}
            raise LookupError(exc.message) from exc
        record["avoid"] |= versions_avoid(result)
        record["count"] = number
        result.notes.insert(1, new_version_note(number))
        return self._answer(session, result, pops, factor, data, number)

    def make_bin(self, token: str) -> tuple[str, bytes]:
        from .export import export_result

        session = self._session(token)
        result = session.get("result")
        if result is None:
            raise LookupError("Kies eerst een tuning.")
        if not result.integrity["ready_for_use"]:
            raise LookupError("De checksumregel voor deze ECU is nog niet vastgelegd (in de app op de server-pc).")
        from .app import bin_name

        name = bin_name(Path(session["name"]).stem, result, session.get("version", 1))
        target = self.output_dir()
        target.mkdir(parents=True, exist_ok=True)
        final = target / name
        if not final.exists():
            final, _report = export_result(result, session["path"], target, name, self.package())
        if self.log:
            self.log.info("Web: gemaakt %s", final.name)
        return final.name, final.read_bytes()


class _Handler(BaseHTTPRequestHandler):
    service: TuneService
    server_version = "OLSTuner"

    def log_message(self, fmt, *args):  # quiet; the app log gets the important lines
        pass

    def _allowed(self) -> bool:
        if allowed_client(self.client_address[0]):
            return True
        self.send_error(403)
        return False

    def _json(self, value: dict, status: int = 200) -> None:
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._allowed():
            return
        url = urlparse(self.path)
        if url.path == "/":
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == "/api/bin":
            token = parse_qs(url.query).get("token", [""])[0]
            try:
                name, data = self.service.make_bin(token)
            except LookupError as exc:
                self._json({"error": str(exc)}, 400)
                return
            except Exception as exc:  # export checks refused
                self._json({"error": getattr(exc, "message", str(exc))}, 400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f"attachment; filename=\"{name}\"")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_error(404)

    def do_POST(self):
        if not self._allowed():
            return
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            self._json({"error": "Bestand te groot."}, 413)
            return
        body = self.rfile.read(length)
        try:
            if url.path == "/api/open":
                from urllib.parse import unquote

                name = unquote(self.headers.get("X-File-Name") or "origineel.bin")
                self._json(self.service.recognise(name, body))
            elif url.path in ("/api/tune", "/api/newversion"):
                ask = json.loads(body or b"{}")
                act = self.service.tune if url.path == "/api/tune" else self.service.new_version
                self._json(act(str(ask.get("token", "")), str(ask.get("profile", "")), int(ask.get("level", 0))))
            else:
                self.send_error(404)
        except LookupError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:  # shown on the page; the app keeps running
            self._json({"error": getattr(exc, "message", None) or str(exc)}, 400)


class WebServer:
    """Start/stop from the app. Listens on 127.0.0.1 and the Tailscale address."""

    def __init__(self, service: TuneService, port: int = PORT) -> None:
        self.service = service
        self.port = port
        self.servers: list[ThreadingHTTPServer] = []
        self.addresses: list[str] = []

    @property
    def running(self) -> bool:
        return bool(self.servers)

    def start(self, hosts: list[str] | None = None) -> list[str]:
        if self.running:
            return self.addresses
        handler = type("Handler", (_Handler,), {"service": self.service})
        hosts = hosts if hosts is not None else ["127.0.0.1", *tailscale_addresses()]
        for host in hosts:
            if not allowed_client(host):
                continue  # never on the local network or the internet
            try:
                server = ThreadingHTTPServer((host, self.port), handler)
            except OSError:
                continue
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.servers.append(server)
            self.addresses.append(f"http://{host}:{server.server_address[1]}")
        if not self.servers:
            raise OSError(f"Poort {self.port} is bezet; de server kon niet starten.")
        return self.addresses

    def stop(self) -> None:
        for server in self.servers:
            server.shutdown()
            server.server_close()
        self.servers, self.addresses = [], []


PAGE = """<!doctype html>
<html lang="nl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>OLS Tuner</title>
<style>
:root{--bg:#0d1526;--card:#16233f;--text:#e8f1ff;--muted:#9fb3d1;--accent:#3ee6ff;--ok:#00d49a;--warn:#ff9a3c;--err:#ff3b6b}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 "Segoe UI",system-ui,sans-serif}
main{max-width:760px;margin:0 auto;padding:20px 16px 40px}h1{margin:0 0 4px;font-size:24px}
.sub{color:var(--muted);margin-bottom:18px}.card{background:var(--card);border-radius:10px;padding:16px;margin-bottom:12px}
.card h2{margin:0 0 10px;font-size:16px}.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
button,select,input[type=file]{font:inherit}button{background:#24365e;color:var(--text);border:1px solid #33507f;border-radius:8px;padding:8px 14px;cursor:pointer}
button.primary{background:var(--accent);color:#061020;border-color:var(--accent);font-weight:600}button:disabled{opacity:.45;cursor:default}
select{background:#0f1a30;color:var(--text);border:1px solid #33507f;border-radius:8px;padding:8px;min-width:260px;max-width:100%}
#msg{white-space:pre-wrap;border-left:4px solid var(--accent);padding:10px 12px;background:#101c33;border-radius:6px;display:none}
#msg.ok{border-color:var(--ok)}#msg.warn{border-color:var(--warn)}#msg.error{border-color:var(--err)}
#msg b{display:block;margin-bottom:4px}.muted{color:var(--muted)}#strength{min-width:110px;text-align:center}
</style></head><body><main>
<h1>OLS Tuner</h1><div class="sub">Op afstand: alles gebeurt op de server-pc met zijn eigen bibliotheek.</div>
<div class="card"><h2>1 · Origineel</h2><div class="row"><input type="file" id="file" accept=".bin,.ori,.BIN,.ORI">
<span id="fileinfo" class="muted"></span></div></div>
<div class="card"><h2>2 · Tuning</h2><div class="row"><select id="profile" disabled></select>
<span id="pops" class="row" hidden><button id="softer">Zachter</button><span id="strength">sterkte 100%</span><button id="harder">Harder</button></span></div>
<div class="muted" style="margin-top:6px">Met (TEST) erachter: niet bewezen voor dit bestand, eerst op de auto testen.</div></div>
<div class="card"><h2>3 · Getunde BIN</h2><div class="row"><button id="make" class="primary" disabled>Maak getunde BIN</button>
<button id="newversion" disabled title="Werkt de tune niet op de auto: een andere echte tune uit de bibliotheek">Nieuwe versie</button></div></div>
<div id="msg"></div>
</main><script>
let token=null, level=0, busy=false;
const $=id=>document.getElementById(id);
function show(kind,title,text){const m=$("msg");m.className=kind;m.style.display="block";m.innerHTML="";
 const b=document.createElement("b");b.textContent=title;m.appendChild(b);m.appendChild(document.createTextNode(text||""));}
async function call(url,opts){const r=await fetch(url,opts);const j=await r.json();if(!r.ok)throw new Error(j.error||r.statusText);return j;}
function setBusy(b){busy=b;$("profile").disabled=b||!token;$("softer").disabled=b;$("harder").disabled=b;if(b){$("make").disabled=true;$("newversion").disabled=true;}}
let ready=false;
$("file").onchange=async()=>{const f=$("file").files[0];if(!f)return;setBusy(true);show("info","Bestand wordt herkend…","");
 try{const j=await call("/api/open",{method:"POST",headers:{"X-File-Name":encodeURIComponent(f.name)},body:await f.arrayBuffer()});
  token=j.token;level=0;$("fileinfo").textContent=`${j.name} · ${j.size.toLocaleString("nl-NL")} bytes · ECU ${j.ecu}`;
  const s=$("profile");s.innerHTML="";for(const c of j.choices){const o=document.createElement("option");o.value=c.profile;o.textContent=c.label;s.appendChild(o);}
  s.value=j.default;setBusy(false);await tune();}
 catch(e){token=null;setBusy(false);show("error","Niet gelukt",e.message);}};
$("profile").onchange=()=>{level=0;tune();};
$("softer").onclick=()=>{level--;tune();};$("harder").onclick=()=>{level++;tune();};
$("newversion").onclick=()=>tune("/api/newversion");
async function tune(url){if(!token)return;const again=url==="/api/newversion";setBusy(true);
 show("info",again?"Andere versie wordt gezocht…":"Tuning wordt voorbereid…","");
 try{const j=await call(url||"/api/tune",{method:"POST",body:JSON.stringify({token,profile:$("profile").value,level})});
  if(j.keep){setBusy(false);show("warn",j.title,j.text);$("make").disabled=!ready;$("newversion").disabled=true;
   $("softer").disabled=$("strength").textContent==="sterkte 25%";$("harder").disabled=$("strength").textContent==="sterkte 200%";return;}
  $("pops").hidden=!j.pops;$("strength").textContent=j.strength;
  if(j.pops){const p=parseInt(j.strength.replace(/\\D/g,""));if(p<=25)level=Math.max(level,-5);if(p>=200)level=Math.min(level,7);}
  setBusy(false);$("softer").disabled=j.strength==="sterkte 25%";$("harder").disabled=j.strength==="sterkte 200%";
  if(!j.ok){ready=false;show("error",j.title,j.text);return;}
  ready=j.ready;show(j.evidence==="TEST"||!j.ready?"warn":"ok",j.title,j.text);$("make").disabled=!j.ready;$("newversion").disabled=false;}
 catch(e){setBusy(false);show("error","Niet gelukt",e.message);}}
$("make").onclick=async()=>{setBusy(true);
 try{const r=await fetch("/api/bin?token="+encodeURIComponent(token));
  if(!r.ok){const j=await r.json();throw new Error(j.error);}
  const name=(r.headers.get("Content-Disposition")||"").split('"')[1]||"tune.bin";
  const url=URL.createObjectURL(await r.blob());const a=document.createElement("a");a.href=url;a.download=name;a.click();
  setTimeout(()=>URL.revokeObjectURL(url),5000);show("ok","Gedownload: "+name,"Ook bewaard in de uitvoermap op de server-pc, met rapport.");}
 catch(e){show("error","Niet opgeslagen",e.message);}
 setBusy(false);$("make").disabled=false;$("newversion").disabled=false;};
</script></body></html>
"""
