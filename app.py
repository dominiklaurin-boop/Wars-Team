import os, secrets, hmac, time, re, ipaddress
from functools import wraps
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor
import requests
import threading
from datetime import datetime, timezone
from flask import Flask, request, session, redirect, render_template_string, abort, Response
import csv, io
from collections import Counter
from pathlib import Path
from member_auth import install as install_accounts, safe_post
import json

app=Flask(__name__)
# Noms du jeu issus des catalogues EN/FR de ClashKingAssets.
UNIT_ICONS = json.loads(Path(__file__).with_name("unit_icons.json").read_text(encoding="utf-8"))
GAME_FR = json.loads(Path(__file__).with_name("game_fr.json").read_text(encoding="utf-8"))

@app.template_filter("jeu_fr")
def game_fr(value):
    return GAME_FR.get(value, value)

app.secret_key=os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_SECURE=True,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE="Lax")
TAG="#2GJCVQP2P"
BASE="https://api.clashofclans.com/v1"
cache={}
_http=threading.local()
_refresh_lock=threading.Lock()
_refreshing=set()
_refresh_pool=ThreadPoolExecutor(max_workers=8)
def _refresh_cached(path):
    try: api(path, force=True)
    finally:
        with _refresh_lock: _refreshing.discard(path)
# V25: bounded lock stripes and request metrics (no credentials or payloads).
_api_locks=[threading.Lock() for _ in range(64)]
_api_slots=threading.BoundedSemaphore(8)
_api_metrics=Counter()
_api_metrics_lock=threading.Lock()
_api_failures={}
def api_ttl(path):
    if "/currentwar" in path or "/clanwarleagues/wars/" in path: return 60
    if "/capitalraidseasons" in path or path==clanpath(): return 300
    return 900

def api(path, force=False):
    started=time.monotonic()
    with _api_metrics_lock: _api_metrics["calls"]+=1
    with _api_locks[hash(path)%len(_api_locks)]:
        token=os.environ.get("COC_TOKEN","").strip()
        if not token or not token.isascii() or any(ch.isspace() for ch in token): return _api_fetch(path,force)
        old=cache.get(path)
        if old and (not force and time.monotonic()-old[0]<api_ttl(path) or force and old[0]>=started):
            with _api_metrics_lock: _api_metrics["hits"]+=1
            return old[1],None
        failure=_api_failures.get(path)
        if failure and time.monotonic()<failure[0]:
            if not force and path.startswith("/players/") and old and time.monotonic()-old[0]<3600:
                return old[1],None
            return {},failure[1]
        result=_api_fetch(path,force)
        with _api_metrics_lock:
            _api_metrics["fetch_ms"]+=int((time.monotonic()-started)*1000)
            _api_metrics["fetch_count"]+=1
            if result[1]: _api_metrics["errors"]+=1
        if result[1]:
            if len(_api_failures)>=512: _api_failures.clear()
            _api_failures[path]=(time.monotonic()+15,result[1])
        else: _api_failures.pop(path,None)
        return result

def _api_fetch(path, force=False):
    token=os.environ.get("COC_TOKEN","").strip()
    if not token: return {}, "Clé Supercell non configurée."
    if not token.isascii() or any(ch.isspace() for ch in token): return {}, "Format de clé API invalide."
    old=cache.get(path)
    if old and not force:
        if time.monotonic()-old[0]<api_ttl(path): return old[1],None
        if path.startswith("/players/") and time.monotonic()-old[0]<3600:
            with _refresh_lock:
                if path not in _refreshing:
                    _refreshing.add(path)
                    _refresh_pool.submit(_refresh_cached,path)
            return old[1],None
    try:
        if not hasattr(_http,"session"): _http.session=requests.Session()
        with _api_slots:
            with _api_metrics_lock: _api_metrics["network"]+=1
            r=_http.session.get(BASE+path,headers={"Authorization":"Bearer "+token},timeout=(3,5))
        if r.status_code!=200:
            try: reason=r.json().get("reason","")
            except (ValueError, AttributeError): reason=""
            if reason=="accessDenied.invalidIp":
                try:
                    message=str(r.json().get("message",""))
                    ips=[str(ipaddress.IPv4Address(x)) for x in re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b",message)]
                except (ValueError, AttributeError): ips=[]
                return {}, "Supercell refuse l’adresse IP sortante de Render (403)."+(" IP signalée par Supercell : "+", ".join(ips) if ips else " Adresse exacte non communiquée.")
            if reason=="accessDenied.invalidToken": return {}, "Supercell refuse la clé API (403)."
            return {}, "API Supercell : HTTP "+str(r.status_code)+(" — accès refusé" if r.status_code==403 else "")
        data=r.json()
        if not isinstance(data,dict): return {}, "Réponse Supercell inattendue."
        cache[path]=(time.monotonic(),data)
        if path==clanpath() and data.get("tag")==TAG and isinstance(data.get("memberList"),list):
            archive_donations(data,datetime.now(timezone.utc))
        return data,None
    except (requests.RequestException, ValueError): return {}, "API temporairement inaccessible."
def clanpath(s=""): return "/clans/"+quote(TAG,safe="")+s
def is_primary_admin():
    if session.get("account_tag"):
        return session.get("personal_role")=="admin"
    return session.get("username","").casefold()=="kinim0d1"

app.jinja_env.globals["is_primary_admin"]=is_primary_admin

def auth(f):
    @wraps(f)
    def inner(*a,**kw):
        if not session.get("ok") or not session.get("username") or (not session.get("account_tag") and not os.environ.get("CHEF_PASSWORD")): return redirect("/login")
        return f(*a,**kw)
    return inner
STYLE="""<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><style>*{box-sizing:border-box}body{background:#303c50;color:#fff6e5;font:16px system-ui;margin:0}header{background:#3a475b;border-bottom:3px solid #907244;padding:22px}main{max-width:1150px;margin:auto;padding:22px}h1,h2,h3,a{color:#f1cd88}a{text-decoration:none}nav{display:flex;gap:18px;flex-wrap:wrap}section{background:#3a475b;border:1px solid #394457;border-radius:12px;padding:20px;margin:18px 0;overflow:auto}table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:12px;border-bottom:1px solid #484540}button{background:#394457;color:#fff9ed;border:0;padding:12px 20px;border-radius:8px;cursor:pointer}input{display:block;padding:12px;margin:12px 0;width:100%;max-width:380px}small{color:#c9c0b1}.warn{color:#f1cd88}.cards{display:flex;flex-wrap:wrap;gap:16px}.stat{flex:1;min-width:140px;background:#3a475b;padding:18px;border-radius:8px}body{background:radial-gradient(ellipse at top,#293141,#1b1a1a 55%);min-height:100vh}header{background:linear-gradient(110deg,#1e2430,#272625)}.podium{display:flex;align-items:end;gap:12px;justify-content:center;flex-wrap:wrap}.podium article{flex:1;min-width:130px;text-align:center;padding:20px;background:linear-gradient(#293141,#2b2a28);border:1px solid #907244;border-radius:12px}.bar{background:#54617a;height:12px;border-radius:8px}tr:hover{background:#3a475b}button:hover{background:#c13a3a}details{margin:12px 0}progress{accent-color:#a18049;width:100%}body{background:radial-gradient(ellipse at 85% 0,#293141,transparent 45%),#171717;color:#fff6e5;font:15px system-ui}header{position:fixed;inset:0 auto 0 0;width:235px;background:linear-gradient(165deg,#2a3140,#1b1a1a 65%);border:0;border-right:1px solid #394457;padding:28px 18px;z-index:5}header h1{font-size:25px;margin:0 0 8px}header .brand{font-size:10px;letter-spacing:3px;color:#bb9754;margin-bottom:40px}nav{display:grid;gap:8px}nav a{display:block;padding:13px 12px;border-radius:9px;color:#d1c8b9;font-weight:600}nav a:hover,nav a[aria-current=page]{background:#3a475b;color:#ffe8b7;box-shadow:inset 3px 0 #f1cd88}main{margin:0 0 0 235px;max-width:1500px;padding:32px clamp(18px,4vw,60px)}.hero{position:relative;overflow:hidden;border:1px solid #54617a;border-radius:20px;padding:35px 28px;background:linear-gradient(110deg,#242322,#293141 70%,#293141);margin-bottom:24px;min-height:170px;box-shadow:0 18px 45px #0004}.hero:after{content:'⚔';position:absolute;right:20px;top:-55px;font-size:220px;color:#f1cd88;opacity:.13;pointer-events:none}.hero h2{font-size:clamp(26px,4vw,42px);margin:8px 0;text-transform:uppercase;letter-spacing:1px}.eyebrow{font-size:11px;letter-spacing:3px;color:#f1cd88;font-weight:700}.hero p{color:#f5c96d;margin:0}.stat{background:linear-gradient(145deg,#2d2b29,#252b38);border:1px solid #293141;border-radius:15px;padding:20px;color:#f5c96d;box-shadow:0 8px 20px #0003}.stat h2{font-size:34px;margin:12px 0 0}.stat:before{display:block;font-size:22px;margin-bottom:8px;content:'◆';color:#f1cd88}.stat:nth-child(2):before{content:'♜'}.stat:nth-child(3):before{content:'★'}section{background:linear-gradient(145deg,#292726,#222120);border:1px solid #3e3b38;border-radius:16px;padding:24px;box-shadow:0 12px 32px #0003}section h2{font-size:20px}.podium{align-items:stretch;margin:20px 0 30px}.podium article{background:linear-gradient(150deg,#293141,#2a2827);border-color:#54617a;padding:24px 12px}.podium article:nth-child(2){background:linear-gradient(150deg,#45423d,#2a2827);border-color:#91897e}.podium article:nth-child(3){background:linear-gradient(150deg,#293141,#2a2827);border-color:#54617a}.podium article h2{font-size:32px}.bar{height:10px;background:linear-gradient(90deg,#394457,#ffe8b7)}th{font-size:11px;letter-spacing:1px;text-transform:uppercase;color:#f1cd88;background:#303c50}td,th{border-bottom:1px solid #393734;padding:14px 12px}td a{font-weight:650}button{background:linear-gradient(135deg,#394457,#293141);border:1px solid #c45a46;font-weight:700}input{background:#303c50;border:1px solid #394457;border-radius:9px;color:#fff9ed}a:focus-visible,button:focus-visible,input:focus-visible{outline:2px solid #ffe8b7;outline-offset:3px}.login main{margin:auto;max-width:540px;padding-top:12vh}.login header{position:static;width:auto;border:0;text-align:center;padding:20px}.login header .brand{margin:0}.login nav{display:none}.login section{padding:32px}.login input,.login button{width:100%;max-width:none}@media(max-width:760px){header{position:static;width:auto;padding:18px;border-right:0;border-bottom:1px solid #394457}header .brand{margin-bottom:15px}nav{display:flex;gap:4px}nav a{padding:8px;font-size:13px}main{margin:0;padding:16px}.hero{padding:22px;min-height:140px}.stat{min-width:95px;padding:12px}.stat h2{font-size:25px}section{padding:15px}.podium article{min-width:90px;padding:12px 6px}td,th{padding:10px 8px}}.filters{display:flex;flex-wrap:wrap;gap:12px;align-items:end;margin:16px 0}.filters label{flex:1;min-width:140px;color:#f5c96d;font-size:12px}.filters input,.filters select{display:block;width:100%;max-width:none;margin:6px 0 0;padding:11px;background:#303c50;color:#fff6e5;border:1px solid #394457;border-radius:8px}.filters button{margin:0}.member-table th button{background:none;border:0;padding:0;box-shadow:none;color:#f1cd88;text-align:left;font-size:inherit;white-space:nowrap}.member-table tr[hidden]{display:none}.member-table td{white-space:nowrap}.strategic{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}.strategic article{padding:16px;border:1px solid #394457;border-radius:12px;background:#3a475b}.strategic a{display:inline-block;margin-top:8px}.hero{background:linear-gradient(105deg,#252b38,#293141 65%,#292726)}.hero h2{max-width:75%}.hero img{filter:drop-shadow(0 5px 12px #0008)}.stat,.podium article{transition:transform .2s,border-color .2s}.stat:hover,.podium article:hover{transform:translateY(-3px);border-color:#f1cd88}.unit-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}.unit{padding:14px;background:#303c50;border:1px solid #293141;border-radius:12px}.unit strong{display:block;margin:8px 0}.unit.maxed{border-color:#ffe8b7}.unit-icon{font-size:25px}.compare-form select{max-width:100%;padding:10px;background:#303c50;color:#fff6e5;border:1px solid #394457;border-radius:8px}.th-emblem{display:inline-block;padding:4px 8px;border:1px solid #54617a;border-radius:8px;color:#ffe8b7;background:#3a475b}@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}.unit{position:relative}.unit.maxed{border:2px solid #ffe8b7;background:radial-gradient(ellipse at top right,#394457,#293141 55%,#242322);box-shadow:0 0 16px #f1cd8844,inset 0 0 15px #f1cd8818}.unit.maxed strong,.max-status{color:#ffe8b7}.max-label{float:right;background:#ffe8b7;color:#293141;font-weight:900;font-size:11px;padding:5px 8px;border-radius:6px;letter-spacing:1px}.unit progress{accent-color:#7298d6;height:12px}.unit.maxed progress{accent-color:#ffe8b7}.max-status,.unit-status{font-size:12px;margin-bottom:0}.max-status{font-weight:700}.unit-status{color:#cac1b3}.unit.maxed:hover{box-shadow:0 0 24px #f1cd8866}</style>"""
def page(body,**ctx):
    return render_template_string("""<!doctype html><html lang="fr"><head><meta charset="utf-8"><style>@media(max-width:760px){body{background-attachment:scroll!important}section{scroll-margin-top:16px}img{max-width:100%;height:auto}}@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms!important;transition-duration:.01ms!important;scroll-behavior:auto!important}}</style><title>Wars Team | Quartier général</title><meta name="theme-color" content="#303c50"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"><link rel="manifest" href="/manifest.webmanifest"><link rel="icon" type="image/png" sizes="32x32" href="/static/marque/icone-32.png"><link rel="apple-touch-icon" href="/static/marque/icone-180.png">"""+STYLE+"""<style>body{background:radial-gradient(ellipse at 80% 0,#293141 0,transparent 48%),linear-gradient(140deg,#20201f,#141414);background-attachment:fixed}header{background:linear-gradient(160deg,#2d2b29,#1d1d1c 55%);box-shadow:8px 0 30px #0005}header h1{letter-spacing:.5px;text-shadow:0 2px 10px #cfac6955}nav a{transition:background .18s,transform .18s}nav a:hover{transform:translateX(3px)}.hero{background:linear-gradient(115deg,#242322,#293141 65%,#293141);border:1px solid #a1804966;box-shadow:0 16px 40px #0006,inset 0 1px #ffe8b733}.hero:after{opacity:.08}.clan-crest{position:absolute;right:32px;top:22px;width:110px;height:110px;object-fit:contain;filter:drop-shadow(0 8px 12px #0008)}.hero:has(.clan-crest){padding-right:155px}.hero-emblem{object-fit:contain;display:block;margin:0 auto 5px;filter:drop-shadow(0 3px 5px #0008)}.hero-table th{background:#2b2a28!important;border-bottom:2px solid #a18049}.hero-table tbody tr:nth-child(even){background:#ffffff04}.hero-table tbody tr:hover{background:#cfac6912}.hero-table td.maxhero{box-shadow:inset 0 0 12px #a8cdf222}.hero-table td:nth-last-child(2){color:#f5c96d}.hero-table td:last-child{color:#f5c96d;font-weight:700}.hero-table td:nth-child(11){font-weight:800;color:#ffe8b7}section{border-color:#90724433} @media(max-width:600px){.clan-crest{width:65px;height:65px;right:15px}.hero:has(.clan-crest){padding-right:90px}}</style><style>:root{--gold:#f5c96d;--panel:#262524;--muted:#b8aea0}body{background:radial-gradient(ellipse at 85% 0,#29314155,transparent 55%),#171717;color:#f1eadc}header{overflow-y:auto;background:linear-gradient(165deg,#2c2b29,#1d1c1c 60%);border-right:1px solid #90724444}header h1{font-weight:900;letter-spacing:-.5px}header .brand{margin-bottom:24px}nav a{border:1px solid transparent;transition:background .15s,border-color .15s}nav a:hover,nav a[aria-current=page]{border-color:#a1804944;background:linear-gradient(90deg,#39445766,#2b2928)}main{padding:clamp(16px,3vw,44px)}.hero{border-radius:18px;background:linear-gradient(120deg,#292726,#293141 65%,#293141);box-shadow:0 18px 45px #0005,inset 0 1px #f5c96d44}.hero h2{font-weight:900;letter-spacing:1px}.eyebrow{color:#ffe8b7}section{background:linear-gradient(145deg,#2b2a28,#252b38);border:1px solid #90724433;border-radius:16px}.hero-scroll{padding:0;border-radius:12px}.hero-table{font-variant-numeric:tabular-nums;font-size:13px}.hero-table th{background:#2d2b29!important;border-bottom:2px solid #a18049}.hero-table th button{font-size:11px;letter-spacing:.4px;padding:9px 6px}.hero-table td{padding:12px 9px}.hero-table .hero-symbol{display:block;width:34px;height:34px;line-height:34px;margin:0 auto 6px;border:1px solid #90724477;border-radius:10px;background:linear-gradient(145deg,#394457,#2c2a28);color:#ffe8b7;font-size:21px}.hero-table td.maxhero{background:#263f59;color:#a8cdf2;box-shadow:inset 0 0 0 1px #779ec955}.hero-table td:last-child{color:#ffe8b7}.hero-table td:nth-last-child(2){color:#f1cd88}.hero-table tbody tr:hover{background:#cfac6916}button{border-radius:9px;box-shadow:0 3px 10px #0003}input,select,textarea{background:#303c50;color:#fff6e5;border:1px solid #394457;border-radius:8px}a:focus-visible,button:focus-visible{outline:2px solid #ffe8b7;outline-offset:3px}@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}@media(max-width:700px){main{padding:14px}.hero-table td{padding:9px 7px}.hero h2{font-size:26px}}</style><style>
.wtm-bottom,.wtm-quick,.wtm-menu-toggle{display:none}
@media(max-width:760px){
body{background-attachment:scroll!important}body.dashboard main{padding-bottom:calc(88px + env(safe-area-inset-bottom,0px));min-width:0}
body.dashboard header{padding-top:calc(12px + env(safe-area-inset-top,0px))}
body.dashboard header .brand{margin-bottom:8px}
body.dashboard header nav{display:none!important}
body.dashboard header.wtm-open nav{display:grid!important;grid-template-columns:repeat(2,minmax(0,1fr))}
.wtm-menu-toggle{display:inline-flex;align-items:center;min-height:44px}
.wtm-bottom{display:flex;position:fixed;bottom:0;left:0;right:0;z-index:100;background:#303c50;border-top:1px solid #caa25466;padding:5px 6px calc(5px + env(safe-area-inset-bottom,0px));justify-content:space-around;gap:2px}
.wtm-bottom a,.wtm-bottom button{display:flex;flex:1;min-width:0;min-height:48px;align-items:center;justify-content:center;flex-direction:column;gap:2px;font-size:11px;color:#f5c96d;background:transparent;border:0;box-shadow:none;text-decoration:none;margin:0;padding:4px}
.wtm-bottom [aria-current=page]{background:#caa25422;border-radius:8px;color:#ffe8b7}
.wtm-bottom span{font-size:19px;line-height:1.1}
.wtm-quick{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px}
.wtm-quick a{flex:1 1 135px;display:flex;align-items:center;justify-content:center;min-height:44px;border:1px solid #caa25455;border-radius:9px;background:#3a475b;color:#ffe8b7;text-decoration:none;padding:8px;font-size:13px}
main .hero,main section,main .unit,main button{box-shadow:none!important}
main input:not([type=checkbox]):not([type=radio]),main select,main textarea{font-size:16px;max-width:100%}
main button{min-height:44px}main img{max-width:100%}
}

</style><style>
/* V22.0 Premium Evolution: visual layer only */
:root{--gold:#f5c96d;--panel:#2a3140;--muted:#c3b9ab;--edge:#90724445}
body{background:radial-gradient(ellipse at 85% 0,#29314166,transparent 48%),#181818;color:#fff6e5}
header{background:linear-gradient(165deg,#2c2b29,#1f1f1e 65%);border-color:var(--edge)}
header h1{letter-spacing:.2px}header .brand{color:#cfac69}
nav details{border-bottom-color:#90724422}nav summary{border-radius:8px}nav summary:hover{background:#f5c96d0c}
nav a{transition:background .16s,border-color .16s}nav a:hover{transform:none}nav a[aria-current=page]{border-color:#caa25455;background:linear-gradient(90deg,#39445788,#2c2b29)}
.hero{background:linear-gradient(115deg,#2a2827,#293141 65%,#293141);border-color:#90724477;box-shadow:0 12px 30px #0004,inset 0 1px #f5c96d33}
.hero h2{letter-spacing:.65px}.eyebrow{letter-spacing:2.2px}
section{background:linear-gradient(145deg,#2c2b29,#252423);border-color:var(--edge);box-shadow:0 8px 24px #0003}
.stat{background:linear-gradient(145deg,#302e2c,#2a3140);border-color:#9072444d;box-shadow:0 5px 16px #0003}
.stat:hover,.podium article:hover{transform:translateY(-2px)}
.stat h2{font-variant-numeric:tabular-nums;color:#ffe8b7}
table{font-variant-numeric:tabular-nums}th{color:#f1cd88;background:#3a475b}td,th{border-bottom-color:#ffffff12}
tbody tr:hover{background:#cfac690e}
button{background:linear-gradient(135deg,#394457,#293141);border-color:#b95748;border-radius:9px;box-shadow:0 2px 6px #0003;transition:background .15s,border-color .15s}
button:hover{border-color:#cfac69}button:disabled{opacity:.55;cursor:not-allowed}
.member-table th button{background:none;border:0;box-shadow:none}
input,select,textarea{background:#303c50;border-color:#394457;color:#f6efe2;border-radius:8px}
input:focus,select:focus,textarea:focus{outline:2px solid #f5c96d;outline-offset:2px}
small{color:#c7beb0}progress{accent-color:#cfac69}.bar{background:linear-gradient(90deg,#394457,#f5c96d)}
.login section{background:linear-gradient(145deg,#2d2c2a,#252423);box-shadow:0 16px 40px #0005}
@media(max-width:760px){section{padding:14px;box-shadow:none}.hero{box-shadow:none}.stat{box-shadow:none}.wtm-bottom{background:#303c50;border-top-color:#90724477}.wtm-quick a{background:#3a475b}}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style><style>
/* V22.2–22.4: scoped premium refinements */
.dashboard .v8cards>*,.dashboard .v8composition{border-color:#90724455;box-shadow:0 4px 14px #0003}
.dashboard .v8cards>*{background:linear-gradient(145deg,#302e2c,#2a3140);border-radius:12px}
.dashboard .v8dist{border-color:#90724433}
.dashboard .v8filters,.dashboard .wc-filters{background:#303c50;border:1px solid #90724433;border-radius:10px;padding:10px}
.dashboard .hero-table th{background:#3a475b;color:#f5c96d}
.dashboard .hero-table th button{background:none;border:0;box-shadow:none;color:inherit;padding:6px}
.dashboard .hero-table tbody tr:nth-child(even){background:#ffffff03}
.dashboard .hero-table tbody tr:hover{background:#f5c96d0d}
.dashboard .hero-table .maxhero{color:#a8cdf2;font-weight:700}
.dashboard .v8meter{border-radius:6px}
.dashboard #wtm-main-nav summary{color:#ffe8b7;letter-spacing:.15px;padding-block:10px}
.dashboard #wtm-main-nav a{border-radius:7px}
.dashboard #wtm-main-nav a[aria-current=page]{color:#ffe8b7;box-shadow:inset 3px 0 #f5c96d}
.dashboard #wtm-main-nav a:focus-visible,.dashboard #wtm-main-nav summary:focus-visible{outline:2px solid #f5c96d;outline-offset:2px}
.dashboard #wtm-main-nav details[open]>summary{background:#f5c96d0b}
.dashboard .wc-duel{gap:12px}
.dashboard .wc-side{background:linear-gradient(145deg,#312f2d,#2a3140);border-color:#90724466;border-radius:14px}
.dashboard .wc-side.enemy{background:linear-gradient(145deg,#293141,#2a3140);border-color:#b9574866}
.dashboard .wc-score,.dashboard .lc-score{font-variant-numeric:tabular-nums;color:#ffe8b7}
.dashboard .wc-attack{border-radius:7px;border-color:#90724444}
.dashboard .wc-triple{color:#a8cdf2;border-color:#a8cdf277}
.dashboard .wc-missed{color:#ffaaa0}.dashboard .wc-pending{color:#ffe8b7}.dashboard .wc-complete{color:#a8cdf2}
.dashboard .lc-panel{border-color:#90724455;border-radius:12px}
.dashboard .lc-match{background:#3a475b;border-radius:8px}
.dashboard .lc-match.lc-own,.dashboard .lc-table tr.lc-own{background:#90724418;border-color:#90724477}
@media(max-width:760px){.dashboard .v8cards>*,.dashboard .v8composition{box-shadow:none}.dashboard .v8filters,.dashboard .wc-filters{padding:8px}.dashboard .wc-duel{gap:8px}}
</style><style>
/* V22.5–22.9: final premium refinements, no layout or data changes */
.dashboard .pp-intro{color:#f1cd88}
.dashboard .pp-tabs,.dashboard .cm-tabs{gap:8px}
.dashboard .pp-tabs button,.dashboard .cm-tabs button{background:#3a475b;border:1px solid #54617a88;color:#f5c96d;box-shadow:none}
.dashboard .pp-tabs button[aria-selected=true],.dashboard .cm-tabs button[aria-selected=true]{background:#3a475b;border-color:#f5c96d;color:#ffe8b7}
.dashboard .unit{background:linear-gradient(145deg,#312f2c,#262523);border-color:#9072444d;border-radius:12px}
.dashboard .unit.maxed{background:radial-gradient(ellipse at top,#39445766,transparent 80%),#2a2927;border-color:#f5c96d;box-shadow:0 0 14px #caa25422}
.dashboard .unit-icon{color:#f5c96d}.dashboard .max-label,.dashboard .max-status{color:#ffe8b7}
.dashboard .cm-card{background:linear-gradient(145deg,#312f2c,#272524);box-shadow:0 4px 14px #0003}
.dashboard .cm-filters,.dashboard .filters{border-radius:10px;background:#303c50;padding:10px}
.dashboard .cm-dialog{background:#3a475b;color:#fff6e5;border-color:#907244}
.dashboard .cm-day{border-color:#90724433}
.dashboard .ultimate-note,.dashboard .notify-item{box-shadow:0 4px 14px #0003}
.dashboard .ultimate-note h3,.dashboard .notify-item h3{color:#ffe8b7}
.dashboard .ultimate-note details,.dashboard .notify-item form{border-top:1px solid #ffffff12;padding-top:8px}
.dashboard .podium>*,.dashboard .hof-podium>*{border-radius:12px}
.dashboard .member-table th{color:#f5c96d}
.dashboard .member-table tbody tr:hover{background:#f5c96d0d}
.dashboard .hof-medal{filter:drop-shadow(0 2px 4px #0005)}
.dashboard section h2{color:#ffe8b7}
.dashboard section summary{color:#f5c96d}
.dashboard a:focus-visible,.dashboard button:focus-visible,.dashboard summary:focus-visible{outline:2px solid #f5c96d;outline-offset:2px}
@media(max-width:760px){
.dashboard .wtm-bottom a,.dashboard .wtm-bottom button{min-height:48px;background:transparent;border:0;box-shadow:none}
.dashboard .wtm-bottom [aria-current=page]{background:#caa25422;color:#ffe8b7}
.dashboard .wtm-quick a{border-color:#90724455}
.dashboard .pp-tabs,.dashboard .cm-tabs{gap:5px}
.dashboard .pp-tabs button,.dashboard .cm-tabs button{min-height:44px}
.dashboard .cm-card,.dashboard .ultimate-note,.dashboard .notify-item{box-shadow:none}
.dashboard .cm-filters,.dashboard .filters{padding:8px}
.dashboard input,.dashboard select,.dashboard textarea,.login input{font-size:16px}
}
@media(prefers-reduced-motion:reduce){.dashboard .unit:hover,.dashboard .stat:hover{transform:none}}
</style><style>
.dashboard main{max-width:1800px}.dashboard section{border-radius:14px;border:1px solid #ffffff12;box-shadow:0 5px 18px #0002}.dashboard .hero{border-radius:18px}.dashboard .v8cards article,.dashboard .stat{border:1px solid #90724440;border-radius:13px;background:linear-gradient(145deg,#2d2b29,#222120)}.dashboard .v8cards strong{font-variant-numeric:tabular-nums;color:#ffe8b7}.dashboard table{font-variant-numeric:tabular-nums}.dashboard tbody tr:hover{background:#f1cd8812}.dashboard :focus-visible{outline:2px solid #f5c96d;outline-offset:3px}.px-tools,.px-links{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0}.px-tools button,.px-links a{border:1px solid #90724455;border-radius:9px;padding:9px 12px;background:#3a475b;color:#ffe8b7}.px-links a{text-decoration:none}.px-tools input{flex:1;min-width:160px}.px-results{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:8px}.px-player{padding:12px;border:1px solid #90724440;border-radius:12px;background:#3a475b}.px-player a{color:#ffe8b7;font-weight:700}.px-player small{display:block;color:#cfc6b7}.px-compact table td{padding:5px 8px!important}.px-columns{display:flex;flex-wrap:wrap;gap:10px}.px-columns label{display:inline-flex;align-items:center;gap:4px}.px-columns input{width:auto}.px-hidden{display:none!important}.dashboard .notify-item{border-radius:12px;border-left:3px solid #907244}.dashboard .v8dist i{background:linear-gradient(90deg,#54617a,#ffe8b7);border-radius:6px}.px-sticky th{position:sticky;top:0;z-index:2;background:#3a475b}.px-scroll{overflow-x:auto}.px-tools button:disabled{opacity:.5}@media(max-width:760px){.px-tools button,.px-links a{min-height:44px}.px-results{grid-template-columns:1fr}.px-tools input{font-size:16px}.dashboard section{border-radius:11px}}@media(prefers-reduced-motion:reduce){.dashboard *{transition:none!important}}
</style><style>
.dashboard .podium{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));align-items:end;gap:12px}.dashboard .podium article{min-width:0;overflow-wrap:anywhere;border:1px solid #90724455;border-radius:14px;background:linear-gradient(150deg,#2c2b29,#1f1f1e);padding:18px 10px;text-align:center}.dashboard .podium article:first-child{grid-column:2;grid-row:1;min-height:155px;border-color:#f1cd88;box-shadow:0 0 18px #90724420}.dashboard .podium article:nth-child(2){grid-column:1;grid-row:1;min-height:125px;border-color:#b5ac9d}.dashboard .podium article:nth-child(3){grid-column:3;grid-row:1;min-height:105px;border-color:#a18049}.dashboard .bar{border-radius:8px;background:linear-gradient(90deg,#54617a,#ffe8b7);min-height:7px;max-width:100%}.dashboard .notify-item[data-read="no"]{border-left:4px solid #f5c96d!important}.dashboard .notify-item[data-priority="3"]{border-left-color:#e16d72!important}.dashboard .notify-item[data-read="yes"]{opacity:.85}.dashboard .notify-item h3{font-size:15px}.px-notify-summary{color:#f5c96d;font-size:13px}.dashboard .px-player button{margin:6px 6px 0 0;font-size:12px}.dashboard .px-player a{display:block;overflow-wrap:anywhere}.dashboard .px-player small{margin-top:4px}.dashboard #px-center{padding:12px 16px}.dashboard #px-center details{font-size:13px}.dashboard .px-tools input{margin:0}.dashboard .px-tools button{margin:0}.dashboard .px-links:empty,.dashboard .px-results:empty{display:none}.dashboard .px-sticky th{background:#3a475b}.dashboard .px-scroll{max-width:100%}.dashboard .px-compact td{line-height:1.25}.dashboard .px-tools button:hover,.dashboard .px-links a:hover{border-color:#f5c96d}.dashboard .px-tools button:focus-visible{outline:2px solid #f5c96d}
@media(max-width:760px){.dashboard .podium{gap:5px}.dashboard .podium article{padding:10px 4px;font-size:12px}.dashboard .podium article h3{font-size:13px}.dashboard .px-tools input{flex-basis:100%}.dashboard .px-tools button{flex:1}.dashboard .px-links a{font-size:12px;display:flex;align-items:center}.dashboard .notify-item form{display:flex;flex-wrap:wrap;gap:6px}.dashboard .notify-item button{min-height:44px}.dashboard .px-player button{min-height:44px}.dashboard .px-scroll{overflow-x:auto}}
</style><style id="v28-premium">
body.dashboard .v28-tip summary{cursor:pointer;color:var(--muted);font-size:.85rem}
body.dashboard .v28-tip[open] small{display:block;padding:.5rem 0;line-height:1.45}
body.dashboard .podium article{border-top:3px solid #b2a89a}
body.dashboard .podium article:first-child{border-top-color:#f5c96d}
body.dashboard .podium article:nth-child(3){border-top-color:#a18049}
body.dashboard #px-results[aria-busy=true]{border-inline-start:2px solid #f5c96d;padding-inline-start:.75rem}
/* V28: consistent component treatment across specialized pages */
body.dashboard main :is(.wl-row,.mp-medal,.lc-match,.cm-day,.cm-dialog,.wi-alert,.v8composition,.wc-attack,.px-player){border-radius:12px;box-shadow:none}
body.dashboard main :is(.wl-row,.mp-medal,.lc-match,.cm-day,.cm-dialog,.wc-attack){background:#3a475b}
body.dashboard main :is(.pp-tabs,.cm-tabs,.lc-rounds,.filters,.wc-filters,.v8filters){gap:8px}
body.dashboard main [data-section-tabs]{display:flex;flex-wrap:wrap;gap:6px;align-items:stretch;padding:7px;margin:16px 0;background:#303c50;border:1px solid #54617a;border-radius:12px;max-width:100%;box-sizing:border-box}
body.dashboard main [data-section-tabs]>button{width:auto;flex:0 0 auto;min-height:44px;margin:0;padding:7px 12px;border:1px solid transparent;border-radius:8px;background:transparent;color:#fff6e5;box-shadow:none;font:inherit;font-weight:600}
body.dashboard main [data-section-tabs]>button:hover{background:#3a475b}
body.dashboard main [data-section-tabs]>button[aria-selected=true]{background:#f5c96d;color:#302310;border-color:#f5c96d}
body.dashboard main [data-section-tabs]>button:focus-visible{outline:2px solid #fff6e5;outline-offset:1px}
body.dashboard :is(#wtm-main-nav,.wtm-bottom) a[aria-current=page]{background:#f5c96d;color:#302310;box-shadow:none}
@media(max-width:700px){body.dashboard main [data-section-tabs]{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:thin;scrollbar-color:#a18049 #232322}body.dashboard main [data-section-tabs]>button{white-space:nowrap}}

body.dashboard main :is(.wl-stat,.mp-medal,.lc-panel,.cm-card,.unit,.stat){box-shadow:none}
body.dashboard main .unit.maxed{background:#1e2430;border-color:#a8cdf2}
body.dashboard main .unit.maxed .max-status{color:#a8cdf2}
body.dashboard main .max-label{background:#f5c96d;color:#222121}
body.dashboard main :is(.hero-table,.member-table) th button{background:none;border:0;box-shadow:none;color:#f5c96d}
body.dashboard main :is(.v8meter,.v8dist>div,progress){border-radius:8px;accent-color:#f5c96d}
body.dashboard main .notify-item[data-priority="3"]{border-left-color:#cf6570!important}
body.dashboard main .notify-item[data-read="no"]{border-left-color:#f5c96d}
body.dashboard main .px-player button{background:#3a475b;border-color:#54617a;color:#f5c96d}
body.dashboard main :is(.warn,.wc-missed){color:#f2a39d}
body.dashboard main :is(.wc-complete,.wc-triple){color:#a8cdf2}
body.dashboard main :is(a,button,summary,input,select,textarea):focus-visible{outline:2px solid #f5c96d;outline-offset:3px}
body.dashboard main :is(.hero-scroll,.lc-table,.wi-table,.px-scroll){max-width:100%;overflow-x:auto}
body.dashboard main .v28-shortcuts a:focus-visible{outline:2px solid #f5c96d}
@media(max-width:760px){body.dashboard main :is(.cards,.strategic,.unit-grid){gap:8px}body.dashboard main :is(.stat,.unit,.cm-card){min-width:0;overflow-wrap:anywhere}body.dashboard main .v28-duel strong{font-size:23px}body.dashboard main .v28-war-heading{flex-wrap:wrap}body.dashboard main .v28-primary strong{font-size:23px}body.dashboard main .v28-primary article{gap:8px}}

body.dashboard .v28-primary{grid-template-columns:repeat(2,minmax(0,1fr))}body.dashboard .v28-primary article{min-height:116px}body.dashboard .v28-primary article strong{font-variant-numeric:tabular-nums}body.dashboard .v28-war-heading time{white-space:nowrap}.v28-primary article{display:flex;flex-direction:column;gap:12px}.v28-primary small:first-child{display:flex;align-items:center;gap:7px}.v28-war-heading{display:flex;justify-content:space-between;align-items:center;gap:10px}.v28-war-heading h3{margin:0;color:#f5c96d}.v28-war-heading time{font-size:12px;color:#f5c96d}.v28-duel{display:grid;grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);align-items:center;text-align:center;gap:10px;margin:18px 0}.v28-duel>div{display:grid;justify-items:center;gap:8px;overflow-wrap:anywhere}.v28-duel strong{font-size:26px;color:#f5c96d}.v28-duel .v28-enemy strong{color:#cf6570}.v28-war-bar{height:8px;background:#394457;border-radius:8px;overflow:hidden;margin:12px 0}.v28-war-bar i{display:block;height:100%;background:#f5c96d}.v28-war>a{display:inline-block;margin-top:12px}.v28-extra summary{color:#f5c96d;cursor:pointer}.dashboard .v28-war{overflow:hidden}
:root{--gold:#f5c96d;--panel:#252b38;--muted:#cac1b3;--edge:#495163;color-scheme:dark}
body.dashboard,body.login{background:#303c50;color:#fff6e5;font:15px/1.5 system-ui,sans-serif}
body.dashboard header,body.login header{background:#303c50;border-color:#495163;box-shadow:none}
body.dashboard main{max-width:1500px;padding:24px clamp(16px,3vw,36px)}
body.dashboard .hero,body.login .hero{background:#3a475b;border:1px solid #54617a;border-radius:16px;box-shadow:none;min-height:0;padding:22px 24px;margin-bottom:14px}
body.dashboard .hero:after{display:none}
body.dashboard .hero h2{font-size:clamp(23px,3vw,32px);text-transform:none;letter-spacing:0;max-width:100%;margin:4px 0;color:#f5c96d}
body.dashboard .eyebrow{letter-spacing:1px;color:#f5c96d;font-weight:600}
body.dashboard .hero:has(.clan-crest){padding-left:118px;padding-right:24px}
body.dashboard .clan-crest{left:20px;right:auto;top:50%;transform:translateY(-50%);width:78px;height:88px}
body.dashboard section,body.login section{background:#3a475b;border:1px solid #495163;border-radius:14px;box-shadow:none;padding:18px;margin:14px 0}
body.dashboard .stat,body.dashboard .v8cards article,body.dashboard .unit,body.dashboard .cm-card,body.dashboard .px-player,body.dashboard .strategic article,body.dashboard .notify-item,body.dashboard .ultimate-note{background:#3a475b;border-color:#495163;border-radius:12px;box-shadow:none}
body.dashboard .stat:hover,body.dashboard .podium article:hover{transform:none;border-color:#54617a}
body.dashboard .stat h2,body.dashboard .v8cards strong{color:#f5c96d;font-size:26px;font-weight:700}
body.dashboard .v8cards{gap:8px;margin:12px 0;grid-template-columns:repeat(3,minmax(0,1fr))}
body.dashboard .v8cards article{padding:16px;min-width:0}
body.dashboard .v8cards small{color:#e7decd}
body.dashboard .wc-side,body.dashboard .wc-side.enemy{background:#3a475b;border-color:#54617a;box-shadow:none}
body.dashboard .wc-side.enemy{border-color:#394457}
body.dashboard .wc-side.enemy .wc-score{color:#cf6570}
body.dashboard .lc-match,body.dashboard .lc-panel,body.dashboard .wl-stat,body.dashboard .mp-medal{background:#3a475b;border-color:#495163;box-shadow:none}
body.dashboard .podium article{background:#3a475b;box-shadow:none}
body.dashboard .podium article:first-child{border-color:#f5c96d;box-shadow:none}
body.dashboard .bar,body.dashboard .v8dist i{background:#f5c96d}
body.dashboard table th{background:#303c50;color:#f5c96d}
body.dashboard table td,body.dashboard table th{border-bottom-color:#495163}
body.dashboard input,body.dashboard select,body.dashboard textarea,body.login input{background:#303c50;border-color:#4d4944;color:#fff6e5}
body.dashboard button:not([data-col]),body.login button{border-radius:9px;box-shadow:none}
body.dashboard .px-tools button,body.dashboard .px-links a{background:#3a475b;border-color:#4d4944;color:#f5c96d}
body.dashboard #px-center{background:transparent;border:0;padding:0;margin:0 0 14px}
body.dashboard nav a[aria-current=page]{background:#3a475b;color:#f5c96d}
body.dashboard .v28-shortcuts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:10px 0 16px}
body.dashboard .v28-shortcuts a{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:5px;min-height:72px;background:#3a475b;border:1px solid #495163;border-radius:12px;color:#fff6e5;font-size:13px;text-align:center;padding:8px}
body.dashboard .v28-shortcuts a:hover{border-color:#f5c96d}
.v28-war-shield{width:32px;height:32px;fill:none;stroke:#f5c96d;stroke-width:1.8}
.v28-enemy .v28-war-shield{stroke:#cf6570}
body.dashboard #v28-clan-hero p{margin:0}
body.dashboard .v28-war .v28-war-heading h3{font-size:16px}
body.dashboard .v28-war + #px-center{margin-top:20px}
@media(max-width:760px){
  body.dashboard:has(#v28-clan-hero) header>.brand,
  body.dashboard:has(#v28-clan-hero) header>p{display:none}
  body.dashboard:has(#v28-clan-hero) header>.wtm-menu-toggle{position:absolute;top:12px;right:12px;margin:0}
  body.dashboard:has(#v28-clan-hero) header h1{font-size:20px;margin:4px 120px 4px 0}
  body.dashboard #v8top{position:static;margin-top:12px}
}
.v28-shortcuts svg,.v28-stat-icon{width:22px;height:22px;fill:none;stroke:#f5c96d;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.v28-primary .v28-stat-icon{width:17px;height:17px;flex:none}
.v28-fresh{color:#a8cdf2;font-size:13px}.v28-stale{color:#f1cd88;font-size:13px}
@media(max-width:760px){body.dashboard main{padding:12px 12px calc(88px + env(safe-area-inset-bottom,0px))}body.dashboard header{padding:12px}body.dashboard .hero{padding:16px}body.dashboard .hero:has(.clan-crest){padding-left:88px;padding-right:12px}body.dashboard .clan-crest{left:12px;width:62px;height:70px}body.dashboard .v8cards{grid-template-columns:repeat(2,minmax(0,1fr))}body.dashboard .v8cards article{padding:12px}body.dashboard section{padding:12px}body.dashboard .hero-scroll{padding:0}body.dashboard .v28-shortcuts a{font-size:11px;min-height:64px}body.dashboard .wtm-bottom{background:#3a475b;border-color:#495163}body.dashboard .wtm-quick{display:none}body.dashboard #v8top{bottom:78px}}
@media(prefers-reduced-motion:reduce){body.dashboard *,body.login *{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
</style><link rel="stylesheet" href="{{url_for('static',filename='interface-clan.css')}}?v=5"></head><body class="wars-interface {{ 'login' if request.path=='/login' else 'dashboard' }}"><style>
body.dashboard>header{position:static;width:auto;height:auto;max-height:none;overflow:visible;border:0;border-bottom:1px solid #3b3835;padding:10px clamp(10px,3vw,44px);display:flex;align-items:center;gap:24px}
body.dashboard>header h1,body.dashboard:has(#v28-clan-hero)>header h1{margin:0;font-size:18px}
body.dashboard>main{margin:0 auto}
body.dashboard #wtm-main-nav{display:flex!important;position:static;flex-wrap:wrap;align-items:center;gap:4px}
#wtm-main-nav>a,#wtm-main-nav>.nav-more>summary{display:block;padding:10px;color:#f5c96d;font-weight:650;cursor:pointer}
#wtm-main-nav>.nav-more{margin:0;padding:0;border:0}
#wtm-main-nav .nav-directory{position:absolute;z-index:30;left:1rem;right:1rem;display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;padding:16px;border:1px solid #46433e;border-radius:10px;background:#3a475b;box-shadow:0 10px 30px #0008}
#wtm-main-nav .nav-directory a{display:block;padding:7px}
@media(max-width:760px){body.dashboard>header{display:block}body.dashboard>header h1{padding-left:8px}body.dashboard #wtm-main-nav{justify-content:space-between}#wtm-main-nav>a,#wtm-main-nav>.nav-more>summary{padding:10px 4px}#wtm-main-nav .nav-directory{max-height:65vh;overflow:auto}}
body.dashboard #wtm-main-nav { flex: 1; min-width: 0; }
#wtm-main-nav .nav-comptes { display: flex; align-items: center; gap: 4px; margin-inline-start: auto; }
#wtm-main-nav .nav-comptes a { display: inline-flex; align-items: center; padding: 10px; border-radius: 8px; color: var(--wt-secondary); font-weight: 650; text-decoration: none; }
@media(max-width:760px) {
  #wtm-main-nav .nav-comptes { flex-basis: 100%; justify-content: flex-end; }
  #wtm-main-nav .nav-comptes a { min-height: 44px; }
}
</style><a class="skip-content" href="#contenu-principal">Aller au contenu</a><header><h1><img src="/static/marque/icone-180.png" width="38" height="38" alt="">Wars Team</h1>{% if session.get("ok") %}<nav id="wtm-main-nav" data-account="{{session.get('username','')}}" aria-label="Navigation principale">
{% if session.get("personal_role") in ("aine","membre") %}<a href="/" {% if request.path=="/" %}aria-current="page"{% endif %}>Accueil</a><a href="/rankings">Classements</a>{% if session.personal_role=="aine" %}<a href="/monthly">Performances</a><a href="/warlog">Guerres</a>{% endif %}<a href="/logout">Déconnexion</a>{% else %}{% for path,label in [("/","Accueil"),("/war","Guerres"),("/cwl","CWL"),("/members","Joueurs")] %}<a href="{{path}}" {% if request.path==path %}aria-current="page"{% endif %}>{{label}}</a>{% endfor %}
<details class="nav-more"><summary>Plus</summary><div class="nav-directory">
{% for group,links in [("⚔ Guerres et CWL",[("/war","Guerre actuelle"),("/war-planner","Planificateur de guerre"),("/warlog","Historique guerres"),("/cwl-master","Gestion de la ligue"),("/cwl","Ligue CWL"),("/monthly","Performances mensuelles"),("/war-intelligence","Analyse des guerres")]),("👥 Gestion du clan",[("/members","Gestion des membres"),("/leadership-hq","Quartier général"),("/recruitment","Recrutement et essais"),("/member-evaluation","Évaluation des membres"),("/leadership-objectives","Objectifs et promotions"),("/discipline","Discipline"),("/comments","Commentaires"),("/donations","Dons"),("/capital","Capitale")]),("📈 Performances",[("/progression","Progression"),("/rankings","Classements et récompenses"),("/championship","Championnat du clan"),("/strategy","Stratégie"),("/strategic-assistant","Assistant stratégique"),("/compare","Comparateur"),("/clan-compare","Comparateur de clans")]),("📋 Rapports",[("/reports","Centre des rapports")]),("⚙ Administration",[("/notifications","Notifications")]+([("/administration","Paramètres"),("/login-history","Historique connexions")] if is_primary_admin() else []))] %}<div><strong>{{group}}</strong>{% for path,label in links if path not in ["/war","/cwl","/members"] %}<a href="{{path}}" {% if request.path==path %}aria-current="page"{% endif %}>{{label}}</a>{% endfor %}</div>{% endfor %}<div><a href="/reports/archive" {% if request.path=="/reports/archive" %}aria-current="page"{% endif %}>Archives</a><a href="/logout">Déconnexion</a></div></div></details>{% endif %}{% if session.get("account_tag") %}<div class="nav-comptes">{% if session.get("personal_role")=="admin" %}<a href="/comptes-joueurs"{% if request.path=="/comptes-joueurs" %} aria-current="page"{% endif %}>Comptes joueurs</a>{% endif %}<a href="/mon-compte"{% if request.path=="/mon-compte" %} aria-current="page"{% endif %}>Mon compte</a></div>{% endif %}</nav>{% endif %}</header><main id="contenu-principal" tabindex="-1"{% if request.path.startswith(("/war","/cwl")) %} class="espace-guerre"{% endif %}>{% macro premium_tools() %}<section id="px-center"><div class="px-tools"><input id="px-query" type="search" placeholder="Rechercher un joueur ou une page" aria-label="Recherche globale"><button type="button" id="px-density">Densité</button><button type="button" id="px-favorite">Favori de page</button></div><div id="px-results" class="px-results" aria-live="polite"></div><div class="px-links" id="px-favorites" aria-label="Favoris"></div><details><summary>Préférences du tableau des héros</summary><div id="px-columns" class="px-columns"></div><small>Préférences enregistrées dans ce navigateur, pour ce nom de chef.</small></details></section>{% endmacro %}{% if session.get("ok") and request.path!="/login" and not home_tools %}{{premium_tools()}}{% endif %}"""+body+"""</main><script>
document.querySelectorAll('[data-section-tabs]').forEach(bar=>{
  const tabs=Array.from(bar.querySelectorAll('[role="tab"]'));
  if(!tabs.length)return;
  function update(tab){
    for(const button of tabs)button.tabIndex=button===tab?0:-1;
    if(bar.scrollWidth>bar.clientWidth){
      const bounds=bar.getBoundingClientRect(),item=tab.getBoundingClientRect();
      if(item.left<bounds.left)bar.scrollLeft+=item.left-bounds.left-7;
      else if(item.right>bounds.right)bar.scrollLeft+=item.right-bounds.right+7;
    }
  }
  update(tabs.find(tab=>tab.getAttribute('aria-selected')==='true')||tabs[0]);
  bar.addEventListener('click',e=>{const tab=e.target.closest('[role="tab"]');if(tab)update(tab)});
  bar.addEventListener('keydown',e=>{
    const i=tabs.indexOf(e.target);if(i<0)return;
    const next={ArrowRight:(i+1)%tabs.length,ArrowLeft:(i+tabs.length-1)%tabs.length,Home:0,End:tabs.length-1}[e.key];
    if(next===undefined)return;
    e.preventDefault();tabs[next].focus();tabs[next].click();
  });
});
</script><script>if('serviceWorker' in navigator){navigator.serviceWorker.register('/mobile-sw.js').catch(()=>{})}</script><script>(()=>{const banner=document.createElement('div');banner.setAttribute('role','status');banner.style.cssText='position:fixed;top:0;left:0;right:0;z-index:1100;background:#3a475b;color:#ffe8b7;text-align:center;padding:12px';const update=()=>{if(!navigator.onLine){banner.textContent='Connexion perdue — données non actualisées';if(!banner.isConnected)document.body.appendChild(banner)}else if(banner.isConnected){banner.textContent='Connexion rétablie — ';const a=document.createElement('a');a.href=location.pathname+location.search;a.textContent='Actualiser';banner.appendChild(a)}};addEventListener('offline',update);addEventListener('online',update);addEventListener('pageshow',e=>{if(e.persisted)location.reload()});update()})();</script>{% if session.get("ok") and request.path!="/login" %}<script src="/premium-experience.js" defer></script>{% endif %}<script>(()=>{const copy=document.getElementById('wc-copy');
if(copy) copy.addEventListener('click', async () => {
    const message=document.getElementById('wc-message');
    const status=document.getElementById('wc-copy-status');
    try {
        await navigator.clipboard.writeText(message.value);
        status.textContent='Message copié.';
    } catch {
        message.hidden=false;
        message.focus();
        message.select();
        status.textContent='Sélectionne Copier pour récupérer le message.';
    }
});
})();</script></body></html>""",**ctx)

@app.route("/manifest.webmanifest")
def mobile_manifest():
    import json
    return Response(json.dumps({"id":"/","name":"Wars Team","short_name":"Wars Team","lang":"fr","start_url":"/","scope":"/","display":"standalone","background_color":"#303c50","theme_color":"#303c50","icons":[{"src":"/static/marque/icone-192.png","sizes":"192x192","type":"image/png","purpose":"any"},{"src":"/static/marque/icone-512.png","sizes":"512x512","type":"image/png","purpose":"any"},{"src":"/static/marque/icone-adaptative.png","sizes":"512x512","type":"image/png","purpose":"maskable"}]}),mimetype="application/manifest+json")

@app.route("/mobile-icon/<int:size>.png")
def mobile_icon(size):
    if size not in (180,192,512): abort(404)
    return app.send_static_file(f"marque/icone-{size}.png")

@app.route("/mobile-sw.js")
def mobile_worker():
    return Response("""self.addEventListener('install',event=>{event.waitUntil(self.skipWaiting())});
self.addEventListener('activate',event=>{event.waitUntil(self.clients.claim())});
self.addEventListener('push',event=>{
  let payload={};
  try{payload=event.data.json()}catch{}
  const body=typeof payload.body==='string'?payload.body:'Consulte la guerre dans Wars Team.';
  event.waitUntil(self.registration.showNotification(payload.test?'Wars Team · Notification test':'Wars Team · Guerre de clan',{
    body, icon:'/static/marque/icone-192.png', tag:payload.test?'wt-war-test':'wt-war-alert'
  }));
});
self.addEventListener('notificationclick',event=>{
  event.notification.close();
  const target=new URL('/war?filtre=restantes',self.location.origin).href;
  event.waitUntil((async()=>{
    const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
    const open=windows.find(client=>client.url===target);
    return open?open.focus():self.clients.openWindow(target);
  })());
});

const offline='<!doctype html><html lang="fr"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Wars Team hors ligne</title><style>body{background:#303c50;color:#f5c96d;font:18px system-ui;text-align:center;padding:12vh 24px}a{display:inline-block;padding:16px;color:#171717;background:#f5c96d;border-radius:10px}</style><h1>WARS TEAM</h1><h2>Connexion indisponible</h2><p>Les statistiques privées ne sont pas stockées hors ligne. Reconnectez-vous pour continuer.</p><a href="/">Réessayer</a></html>';
self.addEventListener('fetch',event=>{if(event.request.mode!=='navigate'||event.request.method!=='GET'||new URL(event.request.url).origin!==self.location.origin)return;event.respondWith(fetch(event.request,{cache:'no-store'}).catch(()=>new Response(offline,{status:503,headers:{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store'}})))});
""",mimetype="application/javascript",headers={"Cache-Control":"no-cache"})

@app.after_request
def mobile_privacy_headers(response):
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Referrer-Policy"]="same-origin"
    response.headers["Permissions-Policy"]="camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"]="frame-ancestors 'none'; base-uri 'self'; object-src 'none'; form-action 'self'"
    if request.path not in ("/manifest.webmanifest","/mobile-sw.js") and not request.path.startswith("/mobile-icon/"):
        response.headers["Cache-Control"]="private, no-store, max-age=0"
    return response

@app.route("/health")
def health(): return "OK"
@app.route("/login",methods=["GET","POST"])
def login():
    if request.method=="POST" and request.headers.get("Sec-Fetch-Site")=="cross-site": abort(403)
    password=os.environ.get("CHEF_PASSWORD","")
    session.setdefault("csrf",secrets.token_hex(24))
    safe_post()
    shared_mode=request.args.get("mode")=="migration"
    if shared_mode and legacy_closed(): return redirect("/login")
    chief_list=request.args.get("mode")!="joueur"
    chiefs=[]
    error=""
    if chief_list:
        clan,roster_error=api(clanpath())
        chiefs=sorted((m for m in clan.get("memberList",[]) if m.get("role") in ("leader","coLeader") and m.get("tag") and m.get("name")),
                      key=lambda m:(m["role"]!="leader",m["name"].casefold(),m["tag"]))
        if not chiefs:
            error="La liste des chefs est temporairement indisponible." if roster_error else "Aucun chef ou chef adjoint dans le relevé du clan."
    selected=next((m for m in chiefs if m["tag"]==request.form.get("username")),None)
    if request.method=="POST" and chief_list and selected is None:
        error=error or "Sélectionne un chef ou un chef adjoint de la liste."
    elif request.method=="POST" and not shared_mode:
        response=login_personal()
        if response is not None: return response
        error="Connexion refusée. Si ton nom existe plusieurs fois, utilise ton TAG."
    elif request.method=="POST":
        account_rate_limit()
        name=selected["name"]
        if not re.fullmatch(r"[\w .'-]{2,40}",name):
            error="Choisis un identifiant de 2 à 40 caractères."
        elif password and len(request.form.get("password",""))<=1024 and hmac.compare_digest(request.form.get("password","").encode(),password.encode()):
            try:
                with db() as conn:
                    conn.execute("CREATE TABLE IF NOT EXISTS chef_identities (identifier text PRIMARY KEY, display_name text NOT NULL, first_login timestamptz NOT NULL DEFAULT now(), last_login timestamptz NOT NULL DEFAULT now(), login_count bigint NOT NULL DEFAULT 1)")
                    row=conn.execute("INSERT INTO chef_identities(identifier,display_name) VALUES (%s,%s) ON CONFLICT(identifier) DO UPDATE SET last_login=now(),login_count=chef_identities.login_count+1 RETURNING display_name",(name.casefold(),name)).fetchone()
                    login_history_init(conn)
                    conn.execute("INSERT INTO chef_login_history(identifier,display_name) VALUES (%s,%s)",(name.casefold(),row[0]))
                session.clear()
                session["ok"]=True
                session["username"]=row[0]
                session["csrf"]=secrets.token_hex(24)
                return redirect("/")
            except Exception:
                error="Base des identifiants temporairement indisponible."
        else:
            time.sleep(1)
            error="Connexion refusée."
    return page("""<style>
.login header{display:none}
body.login{background:radial-gradient(ellipse at 18% 30%,#293141,transparent 57%),#1e2430}
body.login main{width:100%;max-width:940px;padding:clamp(24px,7vh,80px) 20px;margin:auto;min-height:100svh;display:grid;align-content:center}
body.login section.premium-login{display:grid;grid-template-columns:minmax(0,.88fr) minmax(0,1.12fr);overflow:hidden;margin:0;padding:0;background:#303c50;border:1px solid #54617a;border-radius:20px;box-shadow:0 20px 64px #0004}
.login-brand{display:flex;flex-direction:column;justify-content:center;align-items:center;gap:12px;padding:40px 20px;text-align:center;border-right:1px solid #a18049;background:linear-gradient(145deg,transparent 48%,#f5c96d14 48.2%,transparent 49%),linear-gradient(35deg,#293141,#394457 68%,#293141)}
.login-emblems{display:flex;align-items:center;justify-content:center;gap:4px;max-width:100%}
.login-portrait{width:clamp(48px,6vw,80px);height:auto;object-fit:contain;filter:drop-shadow(0 4px 6px #1116)}
.login-brand svg{width:clamp(72px,10vw,122px);height:auto;filter:drop-shadow(0 8px 10px #1117)}
.login-brand h1{margin:6px 0 0;color:#fff6e5;font-size:clamp(1.65rem,3vw,2.5rem);line-height:1;letter-spacing:.06em}
.login-brand .eyebrow{color:#ffe8b7;font-size:.72rem;letter-spacing:.09em}
.login-fields{padding:clamp(26px,4vw,50px);min-width:0}
.premium-login h2{font-size:clamp(1.5rem,2.5vw,2rem);line-height:1.15;margin:0 0 24px;color:#fff6e5}
@media(max-width:650px){
body.login main{max-width:480px;min-height:auto;padding:24px 14px}
body.login section.premium-login{grid-template-columns:minmax(0,1fr)}
.login-brand{display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 12px;justify-items:start;text-align:left;padding:18px 22px;border:0;border-bottom:1px solid #a18049}
.login-emblems{grid-row:span 2;gap:0}.login-emblems .login-portrait{width:26px}.login-brand svg{width:38px}
.login-brand h1{align-self:end;margin:0;font-size:1.5rem}
.login-brand .eyebrow{align-self:start;letter-spacing:.04em}
.login-fields{padding:24px 22px}
}
.premium-login label{display:block;color:#fff6e5;font-weight:650;margin-top:16px}
body.login .premium-login :is(input,select){width:100%;max-width:none;min-height:48px;margin:6px 0 0;font:inherit;font-size:16px}
.login-password{position:relative}
.login-password input{padding-right:90px}
body.login .login-toggle{position:absolute;right:4px;bottom:3px;min-height:42px;width:auto;padding:6px 10px;background:transparent;border:0;color:#ffe8b7}
body.login .login-submit{width:100%;min-height:48px;margin:22px 0 12px;background:#f5c96d;color:#302310;border:0;font-weight:750}
body.login .login-submit:hover{background:#ffe8b7}
.premium-login :focus-visible{outline:2px solid #ffe8b7;outline-offset:2px}
.login-error{border-left:3px solid #e99488;background:#392a28;padding:10px 14px;color:#ffe5df}
.login-spinner{display:none;width:14px;height:14px;border:2px solid #fff6;border-top-color:#fff9ed;border-radius:50%;vertical-align:middle;margin-right:8px}.login-submit[aria-busy=true] .login-spinner{display:inline-block;animation:loginspin .8s linear infinite}@keyframes loginspin{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.login-spinner{animation:none!important}}
</style><section class="premium-login"><div class="login-brand"><div class="login-emblems"><img class="logo-connexion" src="/static/marque/embleme.webp" width="180" height="180" alt=""></div><h1>WARS TEAM</h1><div class="eyebrow">QUARTIER GÉNÉRAL · {{clan_tag}}</div></div><div class="login-fields"><h2>{{"Accès des chefs pendant la migration" if shared_mode else "Connexion Wars Team"}}</h2>{% if error %}<p class="login-error" role="alert">{{error}}</p>{% endif %}{% if configured %}<form method="post" id="premiumLoginForm"><input type="hidden" name="csrf" value="{{session.csrf}}">{% if chief_list %}<label for="chefName">Chef ou chef adjoint</label><select id="chefName" name="username" required autocomplete="username"><option value="">Choisir mon compte</option>{% for m in chiefs %}<option value="{{m.tag}}" {% if entered_name==m.tag %}selected{% endif %}>{{m.name}} · {{ "Chef" if m.role=="leader" else "Chef adjoint" }} · {{m.tag}}</option>{% endfor %}</select>{% else %}<label for="chefName">Nom du joueur ou TAG</label><input id="chefName" name="username" placeholder="Ton pseudo Clash of Clans" minlength="2" maxlength="40" required autocomplete="username" value="{{entered_name}}">{% endif %}<label for="chefPassword">{{"Mot de passe commun" if shared_mode else "Mot de passe personnel"}}</label><div class="login-password"><input id="chefPassword" type="password" name="password" placeholder="Ton mot de passe" {% if shared_mode %}maxlength="1024"{% endif %} required autocomplete="current-password"><button class="login-toggle" id="loginToggle" type="button" aria-controls="chefPassword" aria-pressed="false" hidden>Afficher</button></div>{% if not shared_mode %}<details><summary>Première connexion ou mot de passe réinitialisé</summary><p>Saisis WarsTeam comme mot de passe, puis le code reçu en privé. Si tu avais déjà reçu un mot de passe temporaire individuel, utilise-le comme code.</p><label for="activationCode">Code d’activation</label><input id="activationCode" type="password" name="activation_code" autocomplete="one-time-code"></details>{% endif %}<button class="login-submit" id="loginSubmit" type="submit"><span class="login-spinner" aria-hidden="true"></span><span id="loginSubmitText">Se connecter</span></button></form><small>{% if chief_list %}<a href="/login?mode=joueur">Connexion avec mon nom ou mon TAG</a>{% else %}<a href="/login">Liste des chefs</a>{% endif %} · {% if shared_mode %}<a href="/login">Connexion personnelle</a>{% else %}<a href="/activer-administrateur">Première activation de Kinim0d1</a>{% if migration_open %} · <a href="/login?mode=migration">Accès des chefs pendant la migration</a>{% endif %}{% endif %}</small>{% else %}<p>Configuration sécurisée en cours.</p>{% endif %}</div></section><script>(()=>{const f=document.getElementById('premiumLoginForm');if(!f)return;const p=document.getElementById('chefPassword'),t=document.getElementById('loginToggle'),b=document.getElementById('loginSubmit'),s=document.getElementById('loginSubmitText');t.hidden=false;t.addEventListener('click',()=>{const show=p.type==='password';p.type=show?'text':'password';t.textContent=show?'Masquer':'Afficher';t.setAttribute('aria-pressed',String(show))});f.addEventListener('submit',()=>{p.type='password';b.disabled=true;b.setAttribute('aria-busy','true');s.textContent='Connexion en cours…'});window.addEventListener('pageshow',()=>{b.disabled=false;b.removeAttribute('aria-busy');s.textContent='Se connecter';p.type='password';t.textContent='Afficher';t.setAttribute('aria-pressed','false')})})();</script>""",chief_list=chief_list,chiefs=chiefs,configured=bool(password) if shared_mode else True,shared_mode=shared_mode,migration_open=not legacy_closed(),error=error,entered_name=request.form.get("username","")[:40] if request.method=="POST" else "",clan_tag=TAG)

@app.route("/logout")
def logout():
    session.clear()
    response=redirect("/login")
    response.headers["Clear-Site-Data"]='"cache"'
    return response
@app.post("/refresh")
@auth
def refresh():
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    with _refresh_lock:
        for path in list(cache):
            if path not in _refreshing:
                _refreshing.add(path)
                _refresh_pool.submit(_refresh_cached,path)
    return redirect("/")
@app.route("/donations")
@auth
def donations():
    d,e=api(clanpath())
    members=sorted(d.get("memberList",[]),key=lambda m:m.get("donations",0),reverse=True)
    from datetime import date
    month=request.args.get("month",datetime.now(timezone.utc).strftime("%Y-%m"))
    try:
        start=date.fromisoformat(month+"-01")
        end=date(start.year+(start.month==12),start.month%12+1,1)
    except (ValueError,OverflowError): abort(400)
    historical={}; daily={}; history_error=""
    try:
        with db() as conn:
            donation_archive_init(conn)
            records=conn.execute("SELECT tag,name,observed_at,donated,received FROM donation_observations WHERE observed_at >= %s AND observed_at < %s ORDER BY tag,observed_at",(datetime.combine(start,datetime.min.time(),tzinfo=timezone.utc),datetime.combine(end,datetime.min.time(),tzinfo=timezone.utc))).fetchall()
        for tag,name,when,donated,received in records:
            item=historical.setdefault(tag,dict(name=name,tag=tag,donated=0,received=0,count=0,previous=None))
            if item["previous"] is not None:
                prev_d,prev_r=item["previous"]
                gain=max(0,donated-prev_d)
                item["donated"]+=gain
                item["received"]+=max(0,received-prev_r)
                day=when.astimezone(timezone.utc).date().isoformat()
                daily[day]=daily.get(day,0)+gain
            item.update(name=name,count=item["count"]+1,previous=(donated,received))
    except Exception:
        history_error="Historique indisponible ou incomplet."
    history=sorted((p for p in historical.values() if p["count"]>=2),key=lambda p:(-p["donated"],p["name"].casefold()))
    total_d=sum(m.get("donations",0) for m in members)
    total_r=sum(m.get("donationsReceived",0) for m in members)
    donors = [m for m in members if m.get("donations", 0) > 0]
    trend=sorted(daily.items())
    peak=max(daily.values(),default=1) or 1
    return page('<div class="hero"><div class="eyebrow">SAISON ACTUELLE</div><h2>Dons du clan</h2><p>{{d.get("name","Wars Team")}}</p></div>{% if e %}<p class="warn">{{e}}</p>{% else %}<div class="cards"><div class="stat">Dons effectués<h2>{{total_d}}</h2></div><div class="stat">Troupes reçues<h2>{{total_r}}</h2></div><div class="stat">Donateurs actifs<h2>{{donors|length}} / {{members|length}}</h2></div></div>{% endif %}<section><form method="post" action="/refresh"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>Actualiser</button></form><h2>Podium des donateurs · saison actuelle</h2><div class="podium">{% for m in donors[:3] %}<article><h2>{{["🥇","🥈","🥉"][loop.index0]}}</h2><a href="{{url_for("player",tag=m.tag.lstrip("#"))}}">{{m.name}}</a><h3>{{m.donations}} dons</h3></article>{% else %}<p>{{"Données de dons indisponibles." if e else "Aucun don enregistré cette saison."}}</p>{% endfor %}</div><h2>Répartition des dons</h2>{% if donors %}<details><summary>Part des dix premiers donateurs · {{ "%.0f"|format(100*(donors[:10]|sum(attribute="donations"))/total_d) }} % du total</summary>{% for m in donors[:10] %}<p><a href="{{url_for("player",tag=m.tag.lstrip("#"))}}">{{m.name}}</a> · {{m.donations}} dons · {{ "%.1f"|format(100*m.donations/total_d)|replace(".",",") }} %</p><div class="bar" aria-hidden="true" style="width:{{100*m.donations/total_d}}%"></div>{% endfor %}</details>{% endif %}<h2>Liste des joueurs</h2><div class="filters"><label>Recherche<input id="memberSearch" type="search" placeholder="Nom ou tag du joueur"></label><label>Hôtel de ville<select id="memberTh"><option value="">Tous les HDV</option>{% for th in members|map(attribute="townHallLevel")|unique|sort(reverse=true) %}<option value="{{th}}">HDV {{th}}</option>{% endfor %}</select></label><label>Rôle<select id="memberRole"><option value="">Tous les rôles</option><option value="leader">Chef</option><option value="coLeader">Chef adjoint</option><option value="admin">Aîné</option><option value="member">Membre</option></select></label><button type="button" id="memberReset">Réinitialiser</button></div><p id="memberCount" aria-live="polite"></p><table class="member-table" id="memberTable"><thead><tr>{% for key,label in [("name","Joueur"),("th","HDV"),("role","Rôle"),("xp","Niveau XP"),("trophies","Trophées"),("donations","Dons"),("received","Reçus")] %}<th scope="col"><button type="button" data-sort="{{key}}">{{label}} ↕</button></th>{% endfor %}</tr></thead><tbody>{% for m in members %}<tr data-name="{{m.name}}" data-tag="{{m.tag}}" data-th="{{m.townHallLevel}}" data-role="{{m.role}}" data-xp="{{m.expLevel|default(0)}}" data-trophies="{{m.trophies}}" data-donations="{{m.donations}}" data-received="{{m.donationsReceived}}"><td><a href="{{url_for("player",tag=m.tag.lstrip("#"))}}">{{m.name}}</a></td><td><span class="th-emblem">♜ {{m.townHallLevel}}</span></td><td>{{{"leader":"Chef","coLeader":"Chef adjoint","admin":"Aîné","member":"Membre"}.get(m.role,m.role)}}</td><td>{{m.expLevel|default("—")}}</td><td>{{m.trophies}}</td><td>{{m.donations}}</td><td>{{m.donationsReceived}}</td></tr>{% endfor %}</tbody></table><script>(()=>{const table=document.getElementById("memberTable"),body=table.tBodies[0],rows=Array.from(body.rows),search=document.getElementById("memberSearch"),th=document.getElementById("memberTh"),role=document.getElementById("memberRole"),buttons=Array.from(table.querySelectorAll("[data-sort]")),ranks={leader:4,coLeader:3,admin:2,member:1};let key="donations",dir=-1;function update(){const q=search.value.trim().toLocaleLowerCase("fr");let count=0;rows.sort((a,b)=>{let x=a.dataset[key],y=b.dataset[key];return dir*(key==="name"?x.localeCompare(y,"fr",{sensitivity:"base"}):key==="role"?(ranks[x]||0)-(ranks[y]||0):Number(x)-Number(y))||a.dataset.name.localeCompare(b.dataset.name,"fr")});for(const r of rows){r.hidden=!(r.dataset.name.toLocaleLowerCase("fr").includes(q)||r.dataset.tag.toLowerCase().includes(q))||(th.value!==""&&r.dataset.th!==th.value)||(role.value!==""&&r.dataset.role!==role.value);if(!r.hidden)count++;body.appendChild(r)}document.getElementById("memberCount").textContent=count+" / "+rows.length+" joueurs";for(const b of buttons){const active=b.dataset.sort===key;b.parentElement.setAttribute("aria-sort",active?(dir===1?"ascending":"descending"):"none");b.textContent=b.textContent.replace(/[↕↑↓]$/,"")+(active?(dir===1?"↑":"↓"):"↕")}}for(const b of buttons)b.addEventListener("click",()=>{if(key===b.dataset.sort)dir=-dir;else{key=b.dataset.sort;dir=key==="name"?1:-1}update()});search.addEventListener("input",update);th.addEventListener("change",update);role.addEventListener("change",update);document.getElementById("memberReset").addEventListener("click",()=>{search.value=th.value=role.value="";key="donations";dir=-1;update()});update()})();</script></section><section><h2>Historique mensuel des dons</h2><form method="get"><label>Mois <input type="month" name="month" value="{{month}}" required></label><button>Afficher</button></form><p class="warn">{{history_error}}</p><div class="cards"><div class="stat">Dons observés<h2>{{history|sum(attribute="donated")}}</h2></div><div class="stat">Reçus observés<h2>{{history|sum(attribute="received")}}</h2></div><div class="stat">Joueurs avec 2 relevés ou plus<h2>{{history|length}}</h2></div></div><h3>Évolution des dons observés</h3>{% for day,value in trend %}<p>{{day}} · {{value}}<div class="bar" style="width:{{100*value/peak}}%"></div></p>{% else %}<p>Pas encore de variations observées.</p>{% endfor %}<h3>Classement mensuel</h3><table><thead><tr><th>Joueur</th><th>Dons</th><th>Reçus</th><th>Ratio D/R</th><th>Relevés</th></tr></thead><tbody>{% for p in history %}<tr><td>{{p.name}}</td><td>{{p.donated}}</td><td>{{p.received}}</td><td>{{"%.2f"|format(p.donated/p.received) if p.received else "—"}}</td><td>{{p.count}}</td></tr>{% else %}<tr><td colspan="5">Deux relevés minimum nécessaires.</td></tr>{% endfor %}</tbody></table><p>Variations positives entre relevés UTC du mois, attribuées au jour du second relevé. Premier compteur exclu. Les remises à zéro et interruptions peuvent sous-estimer les résultats.</p></section><section><h2>Compteurs actuels Supercell</h2><p>Dons : {{total_d}} · Reçus : {{total_r}} · Ratio : {{"%.2f"|format(total_d/total_r) if total_r else "—"}}</p></section><small>V21.1 · Cache de 15 minutes lors des consultations.</small>',d=d,e=e,tag=TAG,members=members,donors=donors,month=month,history=history,history_error=history_error,total_d=total_d,total_r=total_r,trend=trend,peak=peak)
@app.route("/player/<tag>")
@auth
def player(tag):
    clan,e=api(clanpath())
    if e: return page('<p>{{e}}</p>',e=e),503
    if "#"+tag not in [m.get("tag") for m in clan.get("memberList",[])]: abort(404)
    d,e=api("/players/"+quote("#"+tag,safe=""))
    war_history=[]
    war_error=False
    try:
        import json
        with db() as conn:
            archived=conn.execute("SELECT kind,end_time,payload FROM war_archive WHERE payload->>'state'='warEnded' AND payload->'clan'->'members' @> %s::jsonb ORDER BY end_time DESC LIMIT 100",(json.dumps([{"tag":"#"+tag}]),)).fetchall()
        for kind,end,w in archived:
            m=next((m for m in w.get("clan",{}).get("members",[]) if m.get("tag")=="#"+tag),None)
            if m is None: continue
            attacks=m.get("attacks",[])
            expected=w.get("attacksPerMember",1 if kind=="cwl" else 2)
            war_history.append(dict(kind=kind,day=end[:4]+"-"+end[4:6]+"-"+end[6:8],opponent=w.get("opponent",{}).get("name",""),used=len(attacks),expected=expected,stars=sum(x.get("stars",0) for x in attacks),damage=sum(x.get("destructionPercentage",0) for x in attacks),triples=sum(x.get("stars")==3 for x in attacks),missed=max(0,expected-len(attacks))))
    except Exception:
        war_error=True
        app.logger.warning("Player war history unavailable")
    war_stats={}
    for kind in ("war","cwl"):
        hs=[h for h in war_history if h["kind"]==kind]
        used=sum(h["used"] for h in hs)
        expected=sum(h["expected"] for h in hs)
        stars=sum(h["stars"] for h in hs)
        triples=sum(h["triples"] for h in hs)
        war_stats[kind]=dict(wars=len(hs),used=used,stars=stars,triples=triples,missed=sum(h["missed"] for h in hs),participation=100*used/expected if expected else None,reliability=100*sum(h["missed"]==0 for h in hs)/len(hs) if hs else None,damage=sum(h["damage"] for h in hs)/used if used else None,average=stars/used if used else None,rate=100*triples/used if used else None)
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    today=datetime.now(ZoneInfo("America/Toronto")).date()
    tag_full="#"+tag
    dossier={}; notes=[]; absences=[]; related=[]; daily=[]; comment=None; dossier_errors=[]
    queries=[
        ("membre","SELECT joined_at,account_type,main_tag,watch FROM member_roster WHERE tag=%s",(tag_full,)),
        ("comptes","SELECT tag,name FROM member_roster WHERE active AND (main_tag=%s OR tag=(SELECT main_tag FROM member_roster WHERE tag=%s)) ORDER BY name",(tag_full,tag_full)),
        ("notes","SELECT author,note,observed_at FROM member_note_history WHERE tag=%s ORDER BY observed_at DESC LIMIT 50",(tag_full,)),
        ("commentaire","SELECT comment FROM player_comments WHERE tag=%s",(tag_full,)),
        ("absences","SELECT start_day,end_day,status FROM member_absences WHERE tag=%s ORDER BY start_day DESC LIMIT 50",(tag_full,)),
        ("progression","SELECT day,levels FROM player_daily WHERE tag=%s AND day BETWEEN %s AND %s ORDER BY day",(tag_full,today-timedelta(days=179),today))]
    try:
        with db() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            for key,sql,args in queries:
                try:
                    with conn.transaction():
                        result=conn.execute(sql,args).fetchall()
                    if key=="membre" and result:
                        joined,account,main,watch=result[0]
                        joined_day=joined.astimezone(ZoneInfo("America/Toronto")).date()
                        dossier=dict(joined=joined_day,days=max(0,(today-joined_day).days),account=account,main=main,watch=watch)
                    elif key=="comptes": related=result
                    elif key=="notes": notes=result
                    elif key=="commentaire" and result: comment=result[0][0]
                    elif key=="absences": absences=result
                    elif key=="progression": daily=result
                except Exception: dossier_errors.append(key)
    except Exception: dossier_errors.append("connexion aux archives")
    trend=[]; gain=0; prior=None
    for day,levels in daily:
        if not isinstance(levels,dict): continue
        delta=sum(max(0,v-prior[k]) for k,v in levels.items() if prior is not None and k in prior and isinstance(v,int) and isinstance(prior[k],int))
        gain+=delta
        trend.append(dict(day=day.isoformat(),gain=gain,delta=delta))
        prior=levels
    limits=custom_limits().get(d.get("townHallLevel")) if not e else None
    hero_levels={h.get("name"):h.get("level") for h in d.get("heroes",[]) if h.get("village")=="home"}
    hero_rows=[]
    if limits:
        for name,label,limit in zip(HERO_NAMES,HERO_LABELS,limits):
            if not limit: continue
            level=hero_levels.get(name)
            hero_rows.append(dict(label=label,level=level,limit=limit))
    development=100*sum(min(h["level"],h["limit"]) for h in hero_rows)/sum(h["limit"] for h in hero_rows) if hero_rows and all(isinstance(h["level"],int) for h in hero_rows) and sum(h["limit"] for h in hero_rows)>0 else None
    return page("""<style>
body.dashboard.wars-interface main .player-banner { overflow: hidden; }
body.dashboard.wars-interface main .player-banner::after { z-index: -2; }
.player-banner-hdv {
  position: absolute; inset: 0 1rem 0 auto; height: 100%; width: min(32%, 210px);
  object-fit: contain; pointer-events: none; opacity: .76; z-index: -1;
}
body.dashboard.wars-interface main .player-banner:has(.player-banner-hdv:not([hidden])) {
  padding-inline-end: min(38%, 245px); min-height: 124px; overflow-wrap: anywhere;
}
@media (max-width: 760px) {
  .player-banner-hdv { right: .4rem; width: 29%; }
  body.dashboard.wars-interface main .player-banner:has(.player-banner-hdv:not([hidden])) {
    padding-inline-end: 32%; min-height: 100px;
  }
}
</style>{% set hdv=d.get("townHallLevel") %}<div class="hero player-banner">{% if hdv is integer and 1<=hdv<=19 %}<img class="player-banner-hdv" width="184" height="144" alt="" decoding="async" referrerpolicy="no-referrer" onerror="this.hidden=true" src="https://raw.githubusercontent.com/ClashKingInc/ClashKingAssets/996a639ec887560bead815f76bc3942d1c931930/assets/buildings/home-village/town_hall/level_{{hdv}}.webp">{% endif %}<div class="eyebrow">Fiche joueur</div><h2>{{d.get("name","Joueur")}}</h2><p>{{d.get("tag","")}} · {{e or ""}}</p></div><div class="cards"><div class="stat">HDV<h2>{{d.get("townHallLevel","—")}}</h2></div><div class="stat">Trophées<h2>{{d.get("trophies","—")}}</h2></div><div class="stat">XP<h2>{{d.get("expLevel","—")}}</h2></div><div class="stat">Dons<h2>{{d.get("donations","—")}}</h2></div></div><section><h2>Progression des héros</h2>{% for days in [7,30] %}{% set g=player_gains.get(days) %}<details><summary>{{days}} jours · {{'+' ~ g.total ~ ' niveaux' if g else 'Relevés insuffisants'}}</summary>{% if g %}{% for label,n in g.changes.items() if n %}<p>{{label}} +{{n}}</p>{% else %}<p>Aucun gain observé.</p>{% endfor %}{% endif %}</details>{% endfor %}</section><section><h2>Cinq dernières guerres du joueur</h2>{% for h in war_history[:5] %}<p><strong>{{h.opponent or "Adversaire inconnu"}}</strong> · {{h.day}} · {{ "CWL" if h.kind=="cwl" else "GDC" }}<br>{{h.stars}} ★ · {{h.used}}/{{h.expected}} attaques</p>{% else %}<p>{{"Archives indisponibles." if war_error else "Aucune participation archivée."}}</p>{% endfor %}</section><style>.pp-tabs{display:flex;gap:8px;flex-wrap:wrap;margin:18px 0}.pp-tabs button[aria-selected=true]{background:#caa254;color:#1f1f1e}.pp-panel[hidden]{display:none!important}.pp-intro{color:#f5c96d}@media(max-width:650px){.pp-tabs button{flex:1 1 40%}}</style>{% if dossier_errors %}<p class="warn">Données partiellement indisponibles : {{dossier_errors|join(", ")}}</p>{% endif %}<p class="pp-intro">Dossier individuel · unités, guerres et progression</p><style>
body.dashboard .pp-tabs{display:flex;gap:6px;flex-wrap:wrap;background:#303c50;border:1px solid #54617a;border-radius:14px;padding:8px}
body.dashboard .pp-tabs button[aria-selected=true]{background:#f5c96d;color:#302310}
.pp-panel .unit{position:relative;display:flex;flex-direction:column;align-items:flex-start}
.pp-panel .unit>img,.pp-panel .unit>.unit-icon{width:48px;height:48px;object-fit:contain}
.pp-panel .unit>strong{margin:8px 0 auto}.pp-panel .unit>progress{width:100%}
.pp-panel .unit>.max-label{position:absolute;right:6px;top:6px}
@media(max-width:700px){body.dashboard .pp-tabs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.pp-tabs button{padding:7px;font-size:.84rem}}
</style><div class="pp-tabs" data-section-tabs role="tablist" aria-label="Catégories du profil"><button type="button" role="tab" data-pp="all" aria-selected="true">Toutes les unités</button>{% for key,label in groups %}<button type="button" role="tab" data-pp="{{key}}" aria-selected="false">{{label}} · {{d.get(key,[])|length}}</button>{% endfor %}<button type="button" role="tab" data-pp="war" aria-selected="false">GDC</button><button type="button" role="tab" data-pp="cwl" aria-selected="false">CWL</button><button type="button" role="tab" data-pp="progress" aria-selected="false">Progression</button><button type="button" role="tab" data-pp="dossier" aria-selected="false">Dossier du membre</button></div>{% for key,label in groups %}<section class="pp-panel" data-pp-panel="{{key}}"><h2>{{label}}</h2><div class="unit-grid">{% for item in d.get(key,[]) %}{% set maxed=item.get("maxLevel",0)>0 and item.get("level",0)>=item.get("maxLevel",0) %}<article class="unit {% if maxed %}maxed{% endif %}">{% if item.name in unit_icons %}<img width="48" height="48" style="object-fit:contain" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.hidden=true" src="https://raw.githubusercontent.com/ClashKingInc/ClashKingAssets/996a639ec887560bead815f76bc3942d1c931930/assets/{{unit_icons[item.name]}}">{% else %}<span class="unit-icon">{{{"heroes":"👑","troops":"⚔","spells":"✦","heroEquipment":"🛡"}[key]}}</span>{% endif %}{% if maxed %}<span class="max-label">★ MAX ★</span>{% endif %}<strong>{{item.name|jeu_fr}}</strong><p>Niveau {{item.level}} / {{item.maxLevel}}</p><progress value="{{item.level}}" max="{{item.maxLevel or 1}}"></progress>{% if maxed %}<p class="max-status">✓ Niveau maximum · 100 %</p>{% elif item.get("maxLevel",0)>0 %}<p class="unit-status">{{item.maxLevel-item.level}} niveau(x) restant(s)</p>{% endif %}</article>{% else %}<p>Aucune unité disponible dans cette catégorie.</p>{% endfor %}</div></section>{% endfor %}{% for kind,label in [("war","Guerres classiques"),("cwl","Ligue CWL")] %}<section class="pp-panel" data-pp-panel="{{kind}}" hidden><h2>{{label}} · performances individuelles</h2>{% set s=war_stats[kind] %}{% if war_error %}<p class="warn">Archives indisponibles ou partielles.</p>{% endif %}{% if s.wars %}<div class="cards">{% for name,value in [("Guerres",s.wars),("Attaques",s.used),("Étoiles",s.stars),("3 étoiles",s.triples),("Manquées",s.missed),("Participation",s.participation),("Fiabilité",s.reliability),("Destruction moyenne",s.damage),("Étoiles / attaque",s.average),("Taux de 3 étoiles",s.rate)] %}<div class="stat">{{name}}<h2>{% if value is none %}—{% elif name in ["Participation","Fiabilité","Destruction moyenne","Taux de 3 étoiles"] %}{{"%.1f"|format(value)}} %{% elif name=="Étoiles / attaque" %}{{"%.2f"|format(value)}}{% else %}{{value}}{% endif %}</h2></div>{% endfor %}</div><h3>Historique des guerres terminées</h3><div style="overflow-x:auto"><table><thead><tr><th>Date UTC</th><th>Adversaire</th><th>Attaques</th><th>Étoiles</th><th>Destruction moy.</th><th>3 étoiles</th><th>Manquées</th></tr></thead><tbody>{% for h in war_history if h.kind==kind %}<tr><td>{{h.day}}</td><td>{{h.opponent}}</td><td>{{h.used}} / {{h.expected}}</td><td>{{h.stars}} ★</td><td>{{"%.1f %%"|format(h.damage/h.used) if h.used else "—"}}</td><td>{{h.triples}}</td><td class="{{'warn' if h.missed else ''}}">{{h.missed}}</td></tr>{% endfor %}</tbody></table></div>{% else %}<p>Aucune guerre terminée disponible dans les archives pour ce mode.</p>{% endif %}<small>100 dernières guerres terminées archivées au maximum, tous modes confondus. Participation = attaques utilisées / prévues. Fiabilité = guerres sans attaque manquée / guerres disputées.</small></section>{% endfor %}<section class="pp-panel" data-pp-panel="progress" hidden><h2>Progression · 180 jours</h2>{% if trend|length>1 %}<div class="cards"><div class="stat">Niveaux gagnés<h2>+{{gain}}</h2></div><div class="stat">Relevés<h2>{{trend|length}}</h2></div></div><div style="display:flex;align-items:end;gap:2px;height:140px;overflow:hidden;border-bottom:1px solid #caa254">{% for t in trend %}<div style="flex:1;min-width:1px;background:#caa254;height:{{100*t.gain/(gain or 1)}}%;min-height:2px" title="{{t.day}} : +{{t.gain}} points cumulés"></div>{% endfor %}</div><p>{{trend[0].day}} → {{trend[-1].day}}</p><details><summary>Relevés détaillés</summary>{% for t in trend|reverse %}<p>{{t.day}} · +{{t.delta}} depuis le relevé précédent · {{t.gain}} cumulés</p>{% endfor %}</details>{% else %}<p>Au moins deux relevés sont nécessaires pour mesurer une évolution.</p>{% endif %}<small>1 niveau gagné = 1 point. HDV et unités déjà observées, écarts positifs entre relevés uniquement.</small><h2>Développement des héros</h2><h3>{{"%.1f %%"|format(development) if development is not none else "Non calculable"}}</h3>{% for h in hero_rows %}<p>{{h.label}} · {{h.level if h.level is not none else "—"}} / {{h.limit}}</p>{% if h.level is not none and h.limit>0 %}<progress value="{{[h.level,h.limit]|min}}" max="{{h.limit}}"></progress>{% endif %}{% else %}<p>Plafonds HDV ou profil indisponibles.</p>{% endfor %}<small>Plafonds configurés par les chefs. Une valeur manquante empêche le calcul global.</small></section><section class="pp-panel" data-pp-panel="dossier" hidden><h2>Dossier du membre</h2>{% if dossier %}<p>Arrivée observée : {{dossier.joined}} · {{dossier.days}} jours</p><p>Compte : {{ {"main":"Principal","secondary":"Secondaire"}.get(dossier.account,"Non déclaré") }}</p>{% if dossier.watch %}<p class="warn">⚠ Joueur à surveiller</p>{% endif %}{% if dossier.main %}<p>Compte principal : {{dossier.main}}</p>{% endif %}{% else %}<p>Ancienneté et type de compte non enregistrés.</p>{% endif %}{% for t,n in related %}<p>Compte lié : {{n}} · {{t}}</p>{% endfor %}<h2>Commentaires des chefs</h2>{% if comment is not none %}<p style="white-space:pre-wrap">{{comment}}</p>{% endif %}<details><summary>Historique des notes ({{notes|length}})</summary>{% for author,note,when in notes %}<p><b>{{author}}</b> · {{when.date()}}<br>{{note}}</p>{% else %}<p>Aucune note historique.</p>{% endfor %}</details><a href="/comments">Gérer les commentaires</a><h2>Disponibilités et absences</h2>{% for start,end,status in absences %}<p>{{start}} → {{end}} · {{ {"absent":"Absent","available":"Disponible"}.get(status,status) }}{% if start<=today<=end %} · En cours{% endif %}</p>{% else %}<p>Aucune déclaration enregistrée.</p>{% endfor %}<a href="/members">Gérer le membre et ses disponibilités</a></section><script>(()=>{const buttons=Array.from(document.querySelectorAll(".pp-tabs [data-pp]"));const panels=Array.from(document.querySelectorAll(".pp-panel"));function select(key){buttons.forEach(b=>b.setAttribute("aria-selected",String(b.dataset.pp===key)));panels.forEach(p=>p.hidden=key==="all"?["war","cwl","progress","dossier"].includes(p.dataset.ppPanel):p.dataset.ppPanel!==key)}buttons.forEach(b=>b.addEventListener("click",()=>select(b.dataset.pp)));select("all")})()</script>""",d=d,e=e,unit_icons=UNIT_ICONS,player_gains=recent_hero_gains([tag_full]).get(tag_full,{}),war_history=war_history,war_stats=war_stats,war_error=war_error,dossier=dossier,notes=notes,absences=absences,related=related,comment=comment,trend=trend,gain=gain,hero_rows=hero_rows,development=development,dossier_errors=dossier_errors,today=today,groups=[("heroes","Héros"),("troops","Troupes et familiers"),("spells","Sorts"),("heroEquipment","Équipements")])
WAR="""<style>.wc-duel{display:grid;grid-template-columns:1fr 1fr;gap:14px}.wc-side{background:linear-gradient(145deg,#2f2e2b,#2a3140);border:1px solid #a18049;border-radius:14px;padding:20px;text-align:center}.wc-side.enemy{border-color:#394457;background:linear-gradient(145deg,#293141,#2a3140)}.wc-side h2{margin:8px 0}.wc-side img{width:65px;height:65px;object-fit:contain}.wc-score{font-size:42px;font-weight:800;color:#f5c96d}.wc-side.enemy .wc-score{color:#ef9999}.wc-table td{vertical-align:middle}.wc-attack{display:inline-block;background:#3a475b;border-radius:7px;padding:7px;margin:3px;color:#f5c96d}.wc-triple{background:#3a475b;border:1px solid #caa254}.wc-pending{color:#f5c96d}.wc-missed{color:#ef9999;font-weight:bold}.wc-complete{color:#a8cdf2}.wc-filters{display:flex;gap:10px;flex-wrap:wrap;align-items:center}.wc-filters input{margin:0}.wc-table tr[hidden]{display:none}@media(max-width:700px){.wc-side{padding:10px}.wc-score{font-size:30px}.wc-table td{padding:7px}.wc-side img{width:45px;height:45px}}</style><div class="hero"><div class="eyebrow">V16.1 · CENTRE DE GUERRE</div><h2>Centre de guerre</h2><p>{{states.get(d.get('state'),'État indisponible')}}</p></div>{% if show_war_push %}<details id="war-push" class="card" data-csrf="{{session.csrf}}">
<summary>Alertes de guerre sur mon téléphone</summary>
<p>Un rappel environ 2 h avant la fin d’une guerre de clan si des attaques restent. Rien n’est activé sans ton accord.</p>
<button type="button" data-opt disabled>Activer sur cet appareil</button>
<button type="button" data-test hidden>Envoyer un test</button>
<p role="status" aria-live="polite"></p></details><script src="/war-push.js" defer></script>{% endif %}
{% if e %}<p class="warn">{{e}}</p>{% endif %}{% if d.get('clan') and d.get('opponent') %}<style>.wc-duel{grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);align-items:center}.wc-duel .wc-score{text-align:center;font-variant-numeric:tabular-nums;color:#ffe8b7}.wc-duel .wc-side{min-width:0}.wc-side h2{overflow-wrap:anywhere}.wc-facts{display:flex;align-items:center;justify-content:center;flex-wrap:wrap;gap:8px 24px;background:#3a475b;border-radius:12px;padding:12px;margin:12px 0}.wc-facts p{margin:0}@media(max-width:600px){.wc-duel{gap:4px}.wc-duel .wc-score{font-size:1.2rem}.wc-duel .wc-side{padding:8px}.wc-duel .wc-side h2{font-size:1rem}}</style><div class="wc-duel">{% for side in [d.clan,d.opponent] %}<article class="wc-side {{'enemy' if loop.index==2 else ''}}">{% if side.get('badgeUrls',{}).get('medium') %}<img src="{{side.badgeUrls.medium}}" alt="Blason">{% endif %}<h2>{{side.name}}</h2><p>{{'%.2f'|format(side.get('destructionPercentage',0))}} % destruction</p><progress value="{{side.get('destructionPercentage',0)}}" max="100"></progress><p>{{side.get('attacks',0)}} / {{capacity}} attaques</p></article>{% if loop.first %}<div class="wc-score" aria-label="Score en étoiles">{{d.clan.get('stars',0)}} – {{d.opponent.get('stars',0)}}<small style="display:block;font-size:1rem">★</small></div>{% endif %}{% endfor %}</div><div class="wc-facts">{% if deadline %}<p id="wc-clock" data-end="{{deadline}}">Calcul du temps restant…</p>{% endif %}<a href="#attaques">{{stats[1][0]}} · <b>{{stats[1][1]}}</b></a></div><div class="cards">{% for label,value in stats if label!=stats[1][0] %}<div class="stat">{{label}}<h2>{{value}}</h2></div>{% endfor %}</div><section id="attaques"><h2>Attaques individuelles</h2>
{% if reminder or summary %}<button type="button" id="wc-copy">{{ "Copier le bilan" if summary else "Copier la relance" }}</button>
<textarea id="wc-message" aria-label="Message à copier" readonly hidden>{{summary or reminder}}</textarea>
<span id="wc-copy-status" role="status"></span>{% if tracking %}{% if tracking.error %}<p>Suivi partagé indisponible.</p>{% elif tracking.row %}<p>Relance envoyée par {{tracking.row[0]}} · {{tracking.row[1]}} (Toronto)</p>{% else %}<form method="post" action="/chief-reminder"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="token" value="{{tracking.token}}"><button>Marquer comme envoyée</button></form>{% endif %}{% endif %}{% endif %}
<div class="wc-filters"><input id="wc-search" placeholder="Rechercher un joueur"><select id="wc-filter" aria-label="Filtrer les joueurs"><option value="">Tous les joueurs</option><option value="pending" {% if d.state=="inWar" and request.args.get("filtre")=="restantes" %}selected{% endif %}>{{ "Attaques manquées" if d.state=="warEnded" else "Attaques restantes" }}</option><option value="complete">Toutes utilisées</option><option value="triple">Au moins un 3 étoiles</option></select><select id="wc-sort"><option value="position">Position</option><option value="stars">Étoiles</option><option value="damage">Destruction moyenne</option><option value="remaining">Attaques non utilisées</option></select></div><table class="wc-table"><thead><tr><th>Joueur</th><th>Attaques</th><th>Total ★</th><th>Destruction moy.</th><th>Statut</th></tr></thead><tbody id="wc-rows">{% for p in players %}<tr data-name="{{p.name}}" data-position="{{p.position}}" data-stars="{{p.stars}}" data-damage="{{p.damage if p.damage is not none else -1}}" data-remaining="{{p.remaining}}" data-triples="{{p.triples}}"><td><b>{{p.position}}. {{p.name}}</b><br><small>HDV {{p.hdv}}</small></td><td>{% for a in p.attacks %}<span class="wc-attack {{'wc-triple' if a.stars==3 else ''}}">{{'★'*a.stars}}{{'☆'*(3-a.stars)}} · {{a.damage}} %<br><small>vs {{a.target}}</small></span>{% else %}—{% endfor %}</td><td>{{p.stars}}</td><td>{{'%.1f'|format(p.damage) if p.damage is not none else '—'}}{% if p.damage is not none %} %{% endif %}</td><td class="{{'wc-missed' if p.remaining and d.state=='warEnded' else 'wc-pending' if p.remaining else 'wc-complete'}}">{{p.remaining ~ (' manquée(s)' if d.state=='warEnded' else ' restante(s)') if p.remaining else '✓ Complété'}}</td></tr>{% endfor %}</tbody></table><p id="wc-empty" role="status" hidden>Aucun joueur ne correspond au filtre.</p></section>{% else %}<section>Aucune guerre disponible actuellement.</section>{% endif %}<script>(()=>{const clock=document.getElementById('wc-clock');if(clock){function tick(){const ms=Math.max(0,Date.parse(clock.dataset.end)-Date.now()),s=Math.floor(ms/1000);clock.textContent=(ms?'Temps restant : ':'Échéance atteinte · actualiser les données : ')+Math.floor(s/3600)+' h '+String(Math.floor(s/60)%60).padStart(2,'0')+' min '+String(s%60).padStart(2,'0')+' s'}tick();setInterval(tick,1000)}const body=document.getElementById('wc-rows');if(!body)return;const rows=Array.from(body.rows),search=document.getElementById('wc-search'),filter=document.getElementById('wc-filter'),sort=document.getElementById('wc-sort');function update(){const k=sort.value;rows.sort((a,b)=>(Number(a.dataset[k])-Number(b.dataset[k]))*(k==='position'?1:-1));const frag=document.createDocumentFragment();rows.forEach(r=>{const n=Number(r.dataset.remaining),f=filter.value;r.hidden=!(r.dataset.name.toLowerCase().includes(search.value.toLowerCase())&&(!f||f==='pending'&&n>0||f==='complete'&&n===0||f==='triple'&&Number(r.dataset.triples)>0));frag.appendChild(r)});body.appendChild(frag);document.getElementById('wc-empty').hidden=rows.some(r=>!r.hidden)}[search,filter,sort].forEach(x=>x.addEventListener('input',update));update()})()</script>"""
def chief_tables(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS chief_reminders (event text PRIMARY KEY, author text NOT NULL, sent_at timestamptz NOT NULL DEFAULT now())")
    conn.execute("CREATE TABLE IF NOT EXISTS chief_month_targets (month date PRIMARY KEY, metric text NOT NULL, target integer NOT NULL)")


def reminder_state(event):
    if not event:
        return None
    from itsdangerous import URLSafeTimedSerializer
    token = URLSafeTimedSerializer(app.secret_key, salt="chief-reminder").dumps(event)
    try:
        with db() as conn:
            chief_tables(conn)
            row = conn.execute("SELECT author,to_char(sent_at AT TIME ZONE 'America/Toronto','YYYY-MM-DD HH24:MI') FROM chief_reminders WHERE event=%s",(event,)).fetchone()
        return dict(token=token, row=row)
    except Exception:
        return dict(error=True)


@app.post("/chief-reminder")
@auth
def confirm_reminder():
    from itsdangerous import URLSafeTimedSerializer, BadSignature
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    try:
        event = URLSafeTimedSerializer(app.secret_key, salt="chief-reminder").loads(request.form.get("token",""),max_age=3600)
    except BadSignature: abort(409)
    try:
        with db() as conn:
            chief_tables(conn)
            conn.execute("INSERT INTO chief_reminders(event,author) VALUES(%s,%s) ON CONFLICT DO NOTHING",(event,session["username"]))
    except Exception: return page("<p>Confirmation indisponible. Réessaie dans un instant.</p>"),503
    return redirect("/capital" if event.startswith("Raid ") else "/war" if event.startswith("GDC ") else "/cwl")


def war_center(d,e,kind):
    side=d.get("clan",{})
    opponent=d.get("opponent",{})
    per=d.get("attacksPerMember",1 if kind=="cwl" else 2)
    capacity=d.get("teamSize",len(side.get("members",[])))*per
    targets={m.get("tag"):m.get("name","—") for m in opponent.get("members",[])}
    players=[]
    for m in side.get("members",[]):
        attacks=[dict(stars=a.get("stars",0),damage=a.get("destructionPercentage",0),target=targets.get(a.get("defenderTag"),"—")) for a in sorted(m.get("attacks",[]),key=lambda a:a.get("order",0))]
        players.append(dict(name=m.get("name",""),position=m.get("mapPosition",0),hdv=m.get("townhallLevel",m.get("townHallLevel","—")),attacks=attacks,stars=sum(a["stars"] for a in attacks),damage=sum(a["damage"] for a in attacks)/len(attacks) if attacks else None,remaining=max(0,per-len(attacks)),triples=sum(a["stars"]==3 for a in attacks)))
    deadline=""
    raw=d.get("startTime") if d.get("state")=="preparation" else d.get("endTime") if d.get("state")=="inWar" else None
    if raw:
        try: deadline=datetime.strptime(raw,"%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc).isoformat()
        except ValueError: pass
    stats=[("Attaques à 3 étoiles",sum(p["triples"] for p in players)),("Attaques manquées" if d.get("state")=="warEnded" else "Attaques restantes",sum(p["remaining"] for p in players)),("Écart d’étoiles",side.get("stars",0)-opponent.get("stars",0))]
    reminder = ""
    if not e and d.get("state") == "inWar":
        pending = [p for p in players if p["remaining"]]
        total = sum(p["remaining"] for p in pending)
        if total:
            unit = "attaque restante" if total == 1 else "attaques restantes"
            names = ", ".join(f'{p["name"]} ({p["remaining"]})' for p in pending)
            reminder = f"⚔️ {total} {unit} pour le clan : {names}. Bonne guerre !"
    summary = ""
    if not e and d.get("state") == "warEnded" and all(isinstance(team.get("stars"), int) for team in (side, opponent)):
        summary = f"Bilan de guerre · {side.get('name') or 'Notre clan'} {side['stars']} ★ — {opponent['stars']} ★ {opponent.get('name') or 'Adversaire'}."
        damages = [team.get("destructionPercentage") for team in (side, opponent)]
        if all(isinstance(value, (int, float)) for value in damages):
            summary += f" Destruction : {damages[0]:g} % contre {damages[1]:g} %."
        if isinstance(side.get("attacks"), int) and capacity:
            summary += f" Attaques utilisées : {side['attacks']}/{capacity}."
    event = (("CWL " if kind=="cwl" else "GDC ") + d["endTime"] + " " + opponent["tag"]) if reminder and d.get("endTime") and opponent.get("tag") else None
    return page(WAR,show_war_push=kind=="war",tracking=reminder_state(event),summary=summary,reminder=reminder,d=d,e=e,players=players,deadline=deadline,capacity=capacity,stats=stats,states={"preparation":"Préparation","inWar":"Guerre en cours","warEnded":"Guerre terminée","notInWar":"Aucune guerre en cours"})
@app.route("/war")
@auth
def war():
    d,e=api(clanpath("/currentwar"))
    if not e: observe_war(d,"war")
    return war_center(d,e,"war")
@app.route("/cwl")
@auth
def cwl():
    group,e=api(clanpath("/currentwar/leaguegroup"))
    season=group.get("season","")
    live_season=season if not e and group.get("clans") else ""
    warnings=[]
    saved={}
    try:
        with db() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS cwl_group_archive(season text PRIMARY KEY,payload jsonb NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS cwl_match_archive(season text NOT NULL,tag text NOT NULL,payload jsonb NOT NULL,PRIMARY KEY(season,tag))")
            seasons=[r[0] for r in conn.execute("SELECT season FROM cwl_group_archive ORDER BY season DESC")]
            chosen=request.args.get("season",season or (seasons[0] if seasons else ""))
            if chosen!=season or not group.get("clans"):
                row=conn.execute("SELECT payload FROM cwl_group_archive WHERE season=%s",(chosen,)).fetchone()
                if row: group=row[0];season=chosen
            saved=dict(conn.execute("SELECT tag,payload FROM cwl_match_archive WHERE season=%s",(season,)).fetchall())
    except Exception:
        seasons=[]
        warnings.append("Archives indisponibles.")
    tags=list(dict.fromkeys(t for r in group.get("rounds",[]) for t in r.get("warTags",[]) if t!="#0"))
    live=bool(live_season and season==live_season)
    pending=[t for t in tags if saved.get(t,{}).get("state")!="warEnded"]
    updates={}
    if pending:
        def fetch(t): return t,api("/clanwarleagues/wars/"+quote(t,safe=""))
        with ThreadPoolExecutor(max_workers=8) as pool:
            for t,(w,err) in pool.map(fetch,pending):
                if not err and w.get("state") in ("preparation","inWar","warEnded") and w.get("clan") and w.get("opponent"):
                    updates[t]=w
        if len(updates)<len(pending):
            warnings.append("Certains résultats restent indisponibles chez Supercell. Les derniers relevés disponibles sont affichés.")
        saved.update(updates)
    if live or updates:
        try:
            from psycopg.types.json import Jsonb
            with db() as conn:
                if live:
                    conn.execute("INSERT INTO cwl_group_archive VALUES (%s,%s) ON CONFLICT(season) DO UPDATE SET payload=EXCLUDED.payload",(season,Jsonb(group)))
                for t,w in updates.items():
                    conn.execute("INSERT INTO cwl_match_archive VALUES (%s,%s,%s) ON CONFLICT(season,tag) DO UPDATE SET payload=EXCLUDED.payload WHERE cwl_match_archive.payload->>'state' IS DISTINCT FROM 'warEnded'",(season,t,Jsonb(w)))
        except Exception: warnings.append("Enregistrement des archives indisponible.")
        for w in saved.values(): observe_war(w,"cwl",season)
    if e and "404" in e and group.get("clans"):
        e="Le groupe de ligue est archivé. Les combats sont suivis à partir de leurs identifiants."
    standings={x["tag"]:dict(tag=x["tag"],name=x.get("name",""),stars=0,bonus=0,damage=0,wins=0,played=0) for x in group.get("clans",[])}
    rounds=[]
    for i,r in enumerate(group.get("rounds",[]),1):
        matches=[]
        for t in r.get("warTags",[]):
            w=saved.get(t)
            if not w: continue
            a,b=w.get("clan",{}),w.get("opponent",{})
            ended=w.get("state")=="warEnded"
            for x,y in ((a,b),(b,a)):
                p=standings.get(x.get("tag"))
                if p is None or w.get("state") not in ("inWar","warEnded"): continue
                p["stars"]+=x.get("stars",0)
                p["damage"]+=x.get("destructionPercentage",0)
                if ended:
                    p["played"]+=1
                    if (x.get("stars",0),x.get("destructionPercentage",0))>(y.get("stars",0),y.get("destructionPercentage",0)):
                        p["wins"]+=1;p["bonus"]+=10
            matches.append(dict(tag=t,a=a,b=b,state=w.get("state"),own=TAG in (a.get("tag"),b.get("tag"))))
        rounds.append(dict(number=i,matches=matches,expected=len(r.get("warTags",[]))))
    ranking=sorted(standings.values(),key=lambda p:(p["stars"]+p["bonus"],p["damage"]),reverse=True)
    previous_score = None
    for position, team in enumerate(ranking, 1):
        score = (team["stars"] + team["bonus"], team["damage"])
        if score != previous_score:
            rank = position
        team["rank"] = rank
        previous_score = score
    priority = {"inWar": 0, "preparation": 1, "warEnded": 2}
    candidates = [(r["number"], m) for r in rounds for m in r["matches"]
                  if m["own"] and m["state"] in priority]
    featured = min(candidates, default=None, key=lambda item: (
        priority[item[1]["state"]], item[0] if item[1]["state"] == "preparation" else -item[0]))
    day, match = featured or (1, None)
    complete=sum(saved.get(t,{}).get("state")=="warEnded" for t in tags)
    per_round=len(standings)//2
    final=bool(rounds and per_round and complete==len(tags)==len(rounds)*per_round and all(r["expected"]==per_round for r in rounds))
    return page("""<style>.lc-own{background:#293141!important;color:#ffe8b7}.lc-rounds{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0}.lc-rounds button[aria-selected=true]{background:#caa254;color:#1f1f1e}.lc-match{display:grid;grid-template-columns:1fr auto 1fr;gap:10px;align-items:center;background:#3a475b;border:1px solid #394457;border-radius:12px;padding:14px;margin:8px 0}.lc-match>div:last-child{text-align:right}.lc-score{font-size:24px;color:#f5c96d;font-weight:bold}.lc-panel[hidden]{display:none}.lc-table{overflow-x:auto}.lc-table table{min-width:580px}@media(max-width:650px){.lc-match{padding:8px;gap:5px}.lc-score{font-size:18px}}</style><div class="hero"><div class="eyebrow">Ligue de guerre · {{season or 'Saison indisponible'}}</div>
{% if match %}{% set clan, rival = (match.a,match.b) if match.a.tag==own else (match.b,match.a) %}
<h2>Jour {{day}} · {{rival.get('name','Adversaire inconnu')}}</h2>
<p>{{'Dernier état connu : en cours' if match.state=='inWar' and not live else {'inWar':'En cours','preparation':'En préparation','warEnded':'Dernier match terminé'}[match.state]}}</p>
{% if match.state!='preparation' %}<p class="lc-score">{{clan.name}} {{clan.get('stars','—')}} — {{rival.get('stars','—')}} {{rival.name}} ★</p>{% endif %}
{% if live %}<a href="{{url_for('leaguewar',tag=match.tag.lstrip('#'))}}">Voir le match</a>{% endif %}
{% else %}<h2>Ligue de guerre CWL</h2><p>Aucun match du clan disponible pour cette saison.</p>{% endif %}{% if own_team and (own_team.played or own_team.stars or own_team.damage) %}<p><a href="#classement-cwl">Rang {{ "final" if final else "provisoire" }} : {{own_team.rank}} / {{ranking|length}}</a> · {{own_team.stars+own_team.bonus}} ★, bonus inclus</p>{% endif %}</div>{{premium_tools()}}{% if e %}<p class="warn">{{e}}</p>{% endif %}{% for w in warnings %}<p class="warn">{{w}}</p>{% endfor %}<form method="get"><label>Saison <select name="season">{% for s in seasons %}<option {% if s==season %}selected{% endif %}>{{s}}</option>{% endfor %}</select></label><button>Afficher</button></form><div class="cards"><div class="stat">Clans<h2>{{ranking|length}}</h2></div><div class="stat">Combats disponibles<h2>{{available}} / {{expected}}</h2></div><div class="stat">Combats terminés<h2>{{complete}}</h2></div></div><section><h2 id="classement-cwl">Classement {{ "final" if final else "provisoire" }}</h2><div class="lc-table"><table><thead><tr><th>Rang</th><th>Clan</th><th>Étoiles</th><th>Victoires</th><th>Bonus</th><th>Total ★</th><th>Destruction cumulée</th></tr></thead><tbody>{% for p in ranking %}<tr class="{{'lc-own' if p.tag==own else ''}}"><td>{{p.rank}}</td><td>{{p.name}}</td><td>{{p.stars}}</td><td>{{p.wins}}</td><td>+{{p.bonus}}</td><td><b>{{p.stars+p.bonus}}</b></td><td>{{'%.2f'|format(p.damage)}}</td></tr>{% endfor %}</tbody></table></div><small>10 étoiles bonus par victoire terminée. Les combats en cours contribuent aux étoiles et à la destruction, mais pas aux bonus. Les zones de promotion et relégation ne sont pas affichées sans règles confirmées pour la ligue.</small></section><section><h2>Journées de compétition</h2><div class="lc-rounds" data-section-tabs role="tablist" aria-label="Journées de compétition">{% for r in rounds %}<button type="button" role="tab" data-round="{{r.number}}" aria-selected="{{'true' if r.number==day else 'false'}}">J{{r.number}} · {{r.matches|length}}/{{r.expected}}</button>{% endfor %}</div>{% for r in rounds %}<div class="lc-panel" data-panel="{{r.number}}" {% if r.number!=day %}hidden{% endif %}><h3>Journée {{r.number}}</h3>{% for m in r.matches %}<article class="lc-match {{'lc-own' if m.own else ''}}"><div><b>{{m.a.name}}</b><br><small>{{m.a.get('destructionPercentage',0)}} %</small></div><div style="text-align:center"><div class="lc-score">{{m.a.get('stars',0)}} — {{m.b.get('stars',0)}}</div><small>{{{'warEnded':'Terminée','inWar':'En cours','preparation':'Préparation'}.get(m.state,'Indisponible')}}</small>{% if m.own and live %}<br><a href="{{url_for('leaguewar',tag=m.tag.lstrip('#'))}}">Détails</a>{% endif %}</div><div><b>{{m.b.name}}</b><br><small>{{m.b.get('destructionPercentage',0)}} %</small></div></article>{% else %}<p>Combats pas encore disponibles.</p>{% endfor %}</div>{% endfor %}</section><script>(()=>{const buttons=document.querySelectorAll('[data-round]');buttons.forEach(b=>b.onclick=()=>{buttons.forEach(x=>x.setAttribute('aria-selected',String(x===b)));document.querySelectorAll('.lc-panel').forEach(p=>p.hidden=p.dataset.panel!==b.dataset.round)})})()</script>""",own_team=standings.get(TAG),day=day,match=match,home_tools=True,season=season,seasons=sorted(set(seasons+([season] if season else [])),reverse=True),warnings=warnings,e=e,ranking=ranking,rounds=rounds,own=TAG,available=sum(t in saved for t in tags),expected=sum(r["expected"] for r in rounds),complete=complete,live=live,final=final)
@app.route("/cwl/<tag>")
@auth
def leaguewar(tag):
    group,e=api(clanpath("/currentwar/leaguegroup"))
    if e or "#"+tag not in [t for r in group.get("rounds",[]) for t in r.get("warTags",[])]: abort(404)
    d,e=api("/clanwarleagues/wars/"+quote("#"+tag,safe=""))
    if d.get("opponent",{}).get("tag")==TAG: d=dict(d,clan=d["opponent"],opponent=d["clan"])
    if not e: observe_war(d,"cwl",group.get("season"))
    return war_center(d,e,"cwl")
@app.route("/capital")
@auth
def capital():
    from psycopg.types.json import Jsonb
    d,e=api(clanpath("/capitalraidseasons?limit=5"))
    raids={r["startTime"]:r for r in d.get("items",[]) if isinstance(r,dict) and r.get("startTime")}
    archive_error=""
    try:
        with db() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS capital_raid_archive (start_time text PRIMARY KEY, payload jsonb NOT NULL)")
            if not e:
                for key,r in raids.items():
                    if r.get("state")=="ended":
                        conn.execute("INSERT INTO capital_raid_archive VALUES (%s,%s) ON CONFLICT(start_time) DO NOTHING",(key,Jsonb(r)))
            for key,r in conn.execute("SELECT start_time,payload FROM capital_raid_archive ORDER BY start_time DESC").fetchall():
                raids[key]=r
    except Exception:
        archive_error="Archives indisponibles : historique partiel."
    weekends=sorted(raids,reverse=True)
    selected=request.args.get("week",weekends[0] if weekends else "")
    if selected and selected not in raids: abort(400)
    raid=raids.get(selected,{})
    ended=raid.get("state")=="ended"
    rows=[]
    for m in raid.get("members",[]):
        used=m.get("attacks",0)
        limit=m.get("attackLimit")
        bonus=m.get("bonusAttackLimit")
        capacity=limit+bonus if isinstance(limit,int) and isinstance(bonus,int) else None
        rows.append(dict(name=m.get("name","—"),tag=m.get("tag",""),used=used,loot=m.get("capitalResourcesLooted",0),capacity=capacity,unused=max(0,capacity-used) if capacity is not None and isinstance(m.get("attacks"),int) else None))
    by_loot=sorted(rows,key=lambda p:(-p["loot"],-p["used"],p["name"].casefold()))
    by_attacks=sorted(rows,key=lambda p:(-p["used"],-p["loot"],p["name"].casefold()))
    pending = [p for p in by_attacks if p["unused"] is not None and p["unused"] > 0]
    raid_message = ""
    if raid.get("state") == "ongoing" and pending:
        remaining = sum(p["unused"] for p in pending)
        unit = "attaque restante confirmée" if remaining == 1 else "attaques restantes confirmées"
        players = ", ".join(f'{p["name"]} ({p["unused"]})' for p in pending)
        raid_message = f"Raid de la capitale · {remaining} {unit} : {players}. Bon raid !"
    trend=[dict(key=k,loot=raids[k].get("capitalTotalLoot",0),attacks=raids[k].get("totalAttacks",0),participants=len(raids[k].get("members",[]))) for k in weekends if raids[k].get("state")=="ended"]
    peak=max((r["loot"] for r in trend),default=1) or 1
    participation={}
    for k in weekends:
        r=raids[k]
        if r.get("state")!="ended": continue
        for m in r.get("members",[]):
            if not m.get("tag"): continue
            p=participation.setdefault(m["tag"],dict(name=m.get("name","—"),used=0,capacity=0,weekends=0))
            p["weekends"]+=1
            limit=m.get("attackLimit"); bonus=m.get("bonusAttackLimit")
            if isinstance(limit,int) and isinstance(bonus,int):
                p["used"]+=m.get("attacks",0); p["capacity"]+=limit+bonus
    participants=sorted(participation.values(),key=lambda p:(-p["weekends"],p["name"].casefold()))
    return page("""<div class="hero"><div class="eyebrow">Capitale du clan{% if selected %} · {{selected[6:8]}}/{{selected[4:6]}}/{{selected[:4]}}{% endif %}</div><h2>{{"Bilan du raid" if ended else "Raid en cours" if raid.get("state")=="ongoing" else "Raid du week-end"}}</h2>{% if raid %}<p>Or pillé : <strong>{{raid.get("capitalTotalLoot","—")}}</strong> · Districts détruits : <strong>{{raid.get("enemyDistrictsDestroyed","—")}}</strong> · Participants : <strong>{{rows|length if raid.get("members") is not none else "—"}}</strong></p>{% else %}<p>Aucun raid disponible.</p>{% endif %}</div>{% if raid.get("state")=="ongoing" %}<details class="card"><summary>Voir les attaques restantes</summary>{% for p in pending %}<p><strong>{{p.name}}</strong> · {{p.unused}} {{ "attaque restante" if p.unused==1 else "attaques restantes" }}</p>{% else %}<p>Aucune attaque restante confirmée.</p>{% endfor %}{% if not rows or rows|selectattr("unused","none")|list %}<small>Données de participation incomplètes.</small>{% endif %}{% if raid_message %}<p><button type="button" id="wc-copy">Copier la relance</button></p><textarea id="wc-message" aria-label="Relance de raid à copier" readonly hidden>{{raid_message}}</textarea><span id="wc-copy-status" role="status"></span>{% if tracking %}{% if tracking.error %}<p>Suivi partagé indisponible.</p>{% elif tracking.row %}<p>Relance envoyée par {{tracking.row[0]}} · {{tracking.row[1]}} (Toronto)</p>{% else %}<form method="post" action="/chief-reminder"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="token" value="{{tracking.token}}"><button>Marquer comme envoyée</button></form>{% endif %}{% endif %}{% endif %}</details>{% endif %}{{premium_tools()}}<p class="warn">{{e or ""}} {{archive_error}}</p><section><form method="get"><label>Week-end<select name="week">{% for k in weekends %}<option value="{{k}}" {% if k==selected %}selected{% endif %}>{{k[:4]}}-{{k[4:6]}}-{{k[6:8]}}</option>{% endfor %}</select></label><button>Afficher</button></form><div class="cards"><div class="stat">Or de capitale<h2>{{raid.get("capitalTotalLoot","—")}}</h2></div><div class="stat">Attaques<h2>{{raid.get("totalAttacks","—")}}</h2></div><div class="stat">Participants<h2>{{rows|length}}</h2></div><div class="stat">État<h2>{{"Terminé" if ended else raid.get("state","—")|jeu_fr}}</h2></div></div><h2>Podium de l’or</h2><div class="podium">{% for p in by_loot[:3] %}<article><h2>{{["🥇","🥈","🥉"][loop.index0]}}</h2><b>{{p.name}}</b><p>{{p.loot}} or</p></article>{% endfor %}</div><h2>Classement par or</h2><table><thead><tr><th>Joueur</th><th>Or</th><th>Attaques</th><th>{{"Non utilisées" if ended else "Restantes"}}</th><th>Utilisation</th></tr></thead><tbody>{% for p in by_loot %}<tr><td>{{p.name}}</td><td>{{p.loot}}</td><td>{{p.used}} / {{p.capacity if p.capacity is not none else "—"}}</td><td>{{p.unused if p.unused is not none else "—"}}</td><td>{{"%.0f"|format(100*p.used/p.capacity) if p.capacity else "—"}}{% if p.capacity %}%{% endif %}</td></tr>{% endfor %}</tbody></table><h2>Classement par nombre d’attaques</h2>{% for p in by_attacks %}<p>{{loop.index}}. {{p.name}} · {{p.used}} attaques</p>{% endfor %}<p>Seuls les participants déclarés par Supercell sont évalués. Les membres absents du relevé ne sont pas considérés comme ayant manqué des attaques.</p></section><section><h2>Comparaison des week-ends terminés</h2><table><tr><th>Début UTC</th><th>Or</th><th>Attaques</th><th>Participants</th></tr>{% for r in trend %}<tr><td>{{r.key[:8]}}</td><td>{{r.loot}}<div class="bar" style="width:{{100*r.loot/peak}}%"></div></td><td>{{r.attacks}}</td><td>{{r.participants}}</td></tr>{% endfor %}</table><h2>Participation historique</h2><table><tr><th>Joueur</th><th>Week-ends observés</th><th>Attaques utilisées / capacité connue</th><th>Taux d’utilisation</th></tr>{% for p in participants %}<tr><td>{{p.name}}</td><td>{{p.weekends}}</td><td>{{p.used}} / {{p.capacity}}</td><td>{{"%.1f"|format(100*p.used/p.capacity) if p.capacity else "—"}}{% if p.capacity %}%{% endif %}</td></tr>{% endfor %}</table><p>Historique limité aux raids récupérés par le site. Le taux mesure l’utilisation des attaques disponibles, pas la présence à tous les week-ends.</p></section>""",e=e,archive_error=archive_error,weekends=weekends,selected=selected,raid=raid,ended=ended,rows=rows,by_loot=by_loot,by_attacks=by_attacks,trend=trend,peak=peak,participants=participants,pending=pending,raid_message=raid_message,tracking=reminder_state("Raid "+selected if raid_message else None),home_tools=True)

@app.route("/warlog")
@auth
def warlog():
    d,e=api(clanpath("/warlog?limit=50"))
    rows=[]
    for w in d.get("items",[]):
        side=w.get("clan",{})
        opp=w.get("opponent",{})
        result=w.get("result","unknown")
        if result not in ("win","lose","tie"): result="unknown"
        raw=w.get("endTime","")
        try: day=datetime.strptime(raw,"%Y%m%dT%H%M%S.%fZ").strftime("%d/%m/%Y")
        except ValueError: day=raw or "—"
        rows.append(dict(raw=raw,day=day,name=opp.get("name","—"),result=result,stars=side.get("stars"),enemy=opp.get("stars"),damage=side.get("destructionPercentage"),enemy_damage=opp.get("destructionPercentage"),size=w.get("teamSize","—")))
    rows.sort(key=lambda r:r["raw"],reverse=True)
    counts=Counter(r["result"] for r in rows)
    total=sum(counts[k] for k in ("win","lose","tie"))
    streak=0
    best=0
    run=0
    for r in rows:
        if r["result"]=="win": run+=1;best=max(best,run)
        else: run=0
    for r in rows:
        if r["result"]!="win": break
        streak+=1
    stats=[("Victoires",counts["win"],"win"),("Défaites",counts["lose"],"lose"),("Égalités",counts["tie"],"tie"),("Taux de victoire",f'{100*counts["win"]/total:.1f} %' if total else "—","gold"),("Série actuelle de victoires",streak,"gold"),("Meilleure série observée",best,"gold")]
    return page("""<style>.wl-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin:16px 0}.wl-stat{background:linear-gradient(145deg,#2f2d2b,#252423);border:1px solid #394457;border-radius:12px;padding:16px}.wl-stat strong{display:block;font-size:28px;margin-top:8px}.wl-win{color:#a8cdf2}.wl-lose{color:#ef9999}.wl-tie{color:#cfc6b8}.wl-gold{color:#f5c96d}.wl-strip{display:flex;gap:4px;flex-wrap:wrap;margin:12px 0}.wl-strip span{flex:1;min-width:20px;text-align:center;padding:8px 2px;border-radius:5px;color:#fff9ed}.wl-strip .win{background:#779ec9}.wl-strip .lose{background:#394457}.wl-strip .tie,.wl-strip .unknown{background:#5d5751}.wl-filters{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0}.wl-filters input,.wl-filters select{margin:0}.wl-row{display:grid;grid-template-columns:1.5fr 1fr 1fr;gap:12px;align-items:center;background:#3a475b;border-radius:10px;padding:14px;margin:8px 0;border-left:4px solid #80796f}.wl-row.win{border-color:#a8cdf2}.wl-row.lose{border-color:#ef9999}.wl-row[hidden]{display:none}.wl-score{font-size:21px;color:#f5c96d;font-weight:bold}.wl-bars{display:flex;height:14px;border-radius:8px;overflow:hidden;margin:12px 0}.wl-bars span{min-width:0}.wl-bars .win{background:#779ec9}.wl-bars .lose{background:#394457}.wl-bars .tie{background:#857d73}@media(max-width:650px){.wl-row{grid-template-columns:1fr 1fr}.wl-row>div:last-child{grid-column:1/-1}.wl-stat{padding:12px}}</style><div class="hero"><div class="eyebrow">V16.2 · HISTORIQUE DES GUERRES</div><h2>Historique des guerres</h2><p>Résultats du journal officiel · {{rows|length}} guerres disponibles</p></div><p class="warn">{{e or ""}}</p>{% if rows %}<section><h2>Cinq dernières guerres du clan</h2>{% for r in rows[:5] %}<details><summary><strong>{{{"win":"Victoire","lose":"Défaite","tie":"Égalité"}.get(r.result,"Résultat indisponible")}}</strong> · {{r.day}}</summary><p>Contre {{r.name}} · {{r.stars if r.stars is not none else "—"}} à {{r.enemy if r.enemy is not none else "—"}} ★</p></details>{% endfor %}</section>{% endif %}<div class="wl-stats">{% for label,value,color in stats %}<article class="wl-stat"><small>{{label}}</small><strong class="wl-{{color}}">{{value if not e else '—'}}</strong></article>{% endfor %}</div>{% if total %}<section><h2>Répartition des résultats</h2><div class="wl-bars" aria-label="Répartition des victoires, défaites et égalités">{% for k in ['win','lose','tie'] %}<span class="{{k}}" style="width:{{100*counts[k]/total}}%"></span>{% endfor %}</div><p><span class="wl-win">{{counts.win}} victoires</span> · <span class="wl-lose">{{counts.lose}} défaites</span> · <span class="wl-tie">{{counts.tie}} égalités</span></p><h3>20 dernières guerres</h3><small>De la plus ancienne à la plus récente →</small><div class="wl-strip">{% for r in rows[:20]|reverse %}<span class="{{r.result}}" title="{{r.day}} · {{r.name}}">{{{'win':'V','lose':'D','tie':'N','unknown':'?'}[r.result]}}</span>{% endfor %}</div></section>{% endif %}<section><h2>Résultats détaillés</h2><div class="wl-filters"><input id="wl-search" placeholder="Rechercher un clan"><select id="wl-filter"><option value="">Tous les résultats</option><option value="win">Victoires</option><option value="lose">Défaites</option><option value="tie">Égalités</option><option value="unknown">Non déterminé</option></select></div><p id="wl-count" aria-live="polite"></p>{% for r in rows %}<article class="wl-row {{r.result}}" data-result="{{r.result}}" data-name="{{r.name}}"><div><b>{{r.name}}</b><br><small>{{r.day}} · {{r.size}} vs {{r.size}}</small></div><div><span class="wl-score">{{r.stars if r.stars is not none else '—'}} — {{r.enemy if r.enemy is not none else '—'}} ★</span><br><small>{{r.damage if r.damage is not none else '—'}} % / {{r.enemy_damage if r.enemy_damage is not none else '—'}} %</small></div><div class="wl-{{r.result}}"><b>{{{'win':'VICTOIRE','lose':'DÉFAITE','tie':'ÉGALITÉ','unknown':'NON DÉTERMINÉ'}[r.result]}}</b></div></article>{% else %}<p>Aucun résultat disponible.</p>{% endfor %}</section><small>Statistiques limitées aux 50 guerres maximum renvoyées par Supercell. Les résultats inconnus sont exclus du taux de victoire. Les séries sont limitées à cette période. Le journal officiel ne contient pas le détail des attaques individuelles.</small><script>(()=>{const s=document.getElementById('wl-search'),f=document.getElementById('wl-filter'),rows=Array.from(document.querySelectorAll('.wl-row'));function update(){let n=0;rows.forEach(r=>{r.hidden=!(r.dataset.name.toLowerCase().includes(s.value.toLowerCase())&&(!f.value||r.dataset.result===f.value));if(!r.hidden)n++});document.getElementById('wl-count').textContent=n+' guerre(s) affichée(s)'}s.addEventListener('input',update);f.addEventListener('change',update);update()})()</script>""",rows=rows,stats=stats,counts=dict(win=counts["win"],lose=counts["lose"],tie=counts["tie"]),total=total,e=e)

@app.route("/strategy")
@auth
def strategy():
    clan,e=api(clanpath())
    war,we=api(clanpath("/currentwar"))
    members=clan.get("memberList",[])
    distribution=sorted(Counter(m.get("townHallLevel",0) for m in members).items(),reverse=True)
    side=war.get("clan",{})
    active=war.get("state") in ("inWar","warEnded")
    remaining=[]
    if active:
        for m in side.get("members",[]):
            n=max(0,war.get("attacksPerMember",1)-len(m.get("attacks",[])))
            if n: remaining.append((m.get("name",""),n))
    top=max(members,key=lambda m:m.get("donations",0),default=None)
    return page("""<div class="hero"><div class="eyebrow">WARS TEAM</div><h2>Centre stratégique</h2><p>Situation actuelle du clan</p></div><p class="warn">{{e or ""}}</p><div class="strategic"><article><h2>Effectif</h2><h1>{{members|length if not e else "—"}} / 50</h1></article><article><h2>Roi des dons</h2><h3>{{top.name if top else "—"}}</h3><p>{{top.donations if top else "—"}} dons</p></article><article><h2>Guerre</h2><p>{{we or war.get("state","—")|jeu_fr}}</p><a href="/war">Voir la guerre →</a></article></div><section><h2>Répartition des HDV</h2>{% for h,n in distribution %}<p>HDV {{h}} · {{n}} joueurs</p><div class="bar" title="{{n}} joueurs" style="width:{{100*n/[members|length,1]|max}}%"></div>{% endfor %}</section><section><h2>{{"Attaques manquées" if war.get("state")=="warEnded" else "Attaques restantes"}}</h2>{% if we %}<p>{{we}}</p>{% elif not active %}<p>Aucune guerre en cours ou terminée disponible.</p>{% else %}{% for name,n in remaining %}<p>{{name}} · {{n}}</p>{% else %}<p>Toutes les attaques ont été utilisées.</p>{% endfor %}{% endif %}</section><section><h2>Préparation CWL</h2><p>Liste de candidats à examiner, triée par HDV puis niveau XP. Ce tri ne mesure pas la qualité des attaques.</p><table><tr><th>Joueur</th><th>HDV</th><th>XP</th></tr>{% for m in candidates %}<tr><td><a href="{{url_for("player",tag=m.tag.lstrip("#"))}}">{{m.name}}</a></td><td>{{m.townHallLevel}}</td><td>{{m.expLevel}}</td></tr>{% endfor %}</table></section>""",e=e,we=we,war=war,members=members,distribution=distribution,active=active,remaining=remaining,top=top,candidates=sorted(members,key=lambda m:(m.get("townHallLevel",0),m.get("expLevel",0)),reverse=True))



def report_totals(wars, snapshots, donations, player=""):
    out=dict(wars=0,wins=0,losses=0,ties=0,attacks=0,expected=0,stars=0,damage=0,gains=0,donated=0,received=0)
    coverage=dict(wars=0,progression=0,donations=0)
    for kind,w in wars:
        if w.get("state")!="warEnded": continue
        a,b=w.get("clan",{}),w.get("opponent",{})
        if a.get("tag")!=TAG: continue
        members=[m for m in a.get("members",[]) if not player or m.get("tag")==player]
        if not members: continue
        coverage["wars"]+=1
        out["wars"]+=1
        if all(isinstance(x,(int,float)) for x in (a.get("stars"),b.get("stars"),a.get("destructionPercentage"),b.get("destructionPercentage"))):
            x=(a["stars"],a["destructionPercentage"]); y=(b["stars"],b["destructionPercentage"])
            out["wins" if x>y else "losses" if x<y else "ties"]+=1
        for m in members:
            attacks=m.get("attacks",[])
            out["expected"]+=w.get("attacksPerMember") or (1 if kind=="cwl" else 2)
            out["attacks"]+=len(attacks)
            out["stars"]+=sum(t.get("stars",0) for t in attacks)
            out["damage"]+=sum(t.get("destructionPercentage",0) for t in attacks)
    previous={}
    for day,tag,levels in snapshots:
        if player and tag!=player: continue
        if tag in previous:
            coverage["progression"]+=1
            out["gains"]+=sum(max(0,v-previous[tag][k]) for k,v in levels.items() if k in previous[tag] and isinstance(v,int) and isinstance(previous[tag][k],int))
        previous[tag]=levels
    previous={}
    for stamp,tag,donated,received in donations:
        if player and tag!=player: continue
        if tag in previous:
            coverage["donations"]+=1
            a,b=previous[tag]
            out["donated"]+=max(0,donated-a)
            out["received"]+=max(0,received-b)
        previous[tag]=(donated,received)
    out["missed"]=max(0,out["expected"]-out["attacks"])
    out["participation"]=100*out["attacks"]/out["expected"] if out["expected"] else None
    out["average"]=out["damage"]/out["attacks"] if out["attacks"] else None
    return out,coverage

def report_score(total,coverage):
    return round(min(100,max(0,total["participation"])),1) if coverage["wars"]>=3 and total["participation"] is not None else None

@app.get("/reports")
@auth
def reports():
    from datetime import date,timedelta
    today=datetime.now(timezone.utc).date()
    mode=request.args.get("mode","month")
    if mode not in ("week","month","year","player","custom"): abort(400)
    try:
        selected=date.fromisoformat(request.args.get("date",str(today)))
        if selected>today or selected.year<2012: abort(400)
        if mode=="custom":
            start=date.fromisoformat(request.args.get("start",str(selected)))
            last=date.fromisoformat(request.args.get("end",str(selected)))
            if start>last or last>today or (last-start).days>365: abort(400)
            end=last+timedelta(days=1)
        elif mode=="week": start=selected-timedelta(days=6); end=selected+timedelta(days=1)
        elif mode=="year": start=date(selected.year,1,1); end=date(selected.year+1,1,1)
        else: start=selected.replace(day=1); end=date(start.year+(start.month==12),start.month%12+1,1)
        end=min(end,today+timedelta(days=1))
    except (ValueError,OverflowError): abort(400)
    player=request.args.get("player","") if mode=="player" else ""
    if player and rival_tag(player)!=player: abort(400)
    errors=[]; data={}; names={}
    categories={"wars":"Guerres et CWL","progression":"Progression","donations":"Dons","capital":"Capitale","members":"Membres","strategy":"Stratégie","rivals":"Interclans"}
    sections=[k for k in categories if k in request.args.getlist("section")] if mode=="custom" and request.args.get("configured")=="1" else list(categories)
    if not sections: abort(400)
    queries={
        "wars":("SELECT kind,payload FROM war_archive WHERE end_time >= %s AND end_time < %s AND payload->>'state'='warEnded' ORDER BY end_time",(start.strftime("%Y%m%d"),end.strftime("%Y%m%d"))),
        "progression":("SELECT day,tag,levels FROM player_daily WHERE day >= %s AND day < %s ORDER BY tag,day",(start,end)),
        "donations":("SELECT observed_at,tag,donated,received FROM donation_observations WHERE observed_at >= %s AND observed_at < %s ORDER BY tag,observed_at",(start,end)),
        "names":("SELECT DISTINCT ON(tag) tag,name FROM player_daily ORDER BY tag,day DESC",()),
        "capital":("SELECT payload FROM capital_raid_archive WHERE start_time >= %s AND start_time < %s ORDER BY start_time",(start.strftime("%Y%m%d"),end.strftime("%Y%m%d"))),
        "members":("SELECT event,count(*) FROM member_events WHERE observed_at >= %s AND observed_at < %s GROUP BY event",(start,end))}
    queries["rivals"]=("SELECT day,tag,metrics FROM clan_daily_comparison WHERE day >= %s AND day < %s AND (tag=%s OR tag IN (SELECT tag FROM clan_favorites)) ORDER BY day,tag",(start,end,TAG))
    try:
        with db() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '8s'")
            for key,(sql,args) in queries.items():
                try:
                    with conn.transaction(): data[key]=conn.execute(sql,args).fetchall()
                except Exception: errors.append("Archive indisponible : "+key)
    except Exception: errors.append("Connexion aux archives indisponible.")
    names=dict(data.get("names",[]))
    for kind,w in data.get("wars",[]):
        for m in w.get("clan",{}).get("members",[]):
            if m.get("tag"): names.setdefault(m["tag"],m.get("name",m["tag"]))
    if player and player not in names: abort(404)
    wars=data.get("wars",[]); snapshots=data.get("progression",[]); donations=data.get("donations",[])
    total,coverage=report_totals(wars,snapshots,donations,player)
    groups=[]
    for kind,label in (("war","GDC"),("cwl","CWL")):
        t,c=report_totals([(k,w) for k,w in wars if k==kind],[],[],player)
        groups.append((label,t,c["wars"]))
    capital=[m for (raid,) in data.get("capital",[]) if raid.get("state")=="ended" for m in raid.get("members",[]) if not player or m.get("tag")==player]
    monthly=[]
    if mode=="year":
        for month in range(1,13):
            prefix=f"{start.year}{month:02d}"
            t,c=report_totals([(k,w) for k,w in wars if w.get("endTime","").startswith(prefix)],[r for r in snapshots if r[0].month==month],[r for r in donations if r[0].month==month],player)
            monthly.append((month,t,c))
    comparison=[]
    month_goal=None
    goal_error=""
    if mode=="month":
        previous_start=(start-timedelta(days=1)).replace(day=1)
        previous={}
        try:
            with db() as conn:
                chief_tables(conn)
                month_goal=conn.execute("SELECT metric,target FROM chief_month_targets WHERE month=%s",(start,)).fetchone()
                for source in ("wars","progression","capital"):
                    bounds=(previous_start,start) if source=="progression" else (previous_start.strftime("%Y%m%d"),start.strftime("%Y%m%d"))
                    try:
                        with conn.transaction():
                            previous[source]=conn.execute(queries[source][0],bounds).fetchall()
                    except Exception: errors.append("Comparaison indisponible : "+source)
        except Exception: goal_error="Objectif ou comparaison indisponible."
        for label,period in ((previous_start.strftime("%Y-%m"),previous),(start.strftime("%Y-%m"),data)):
            t,c=report_totals(period.get("wars",[]),period.get("progression",[]),[])
            raids=[r for (r,) in period.get("capital",[]) if r.get("state")=="ended" and isinstance(r.get("members"),list)]
            observations=Counter(tag for _,tag,_ in period.get("progression",[]))
            comparison.append(dict(label=label, attacks=t["participation"],used=t["attacks"],capacity=t["expected"],wars=c["wars"],
                                   raids=len(raids), raiders=round(sum(len(r["members"]) for r in raids)/len(raids),1) if raids else None,
                                   heroes=t["gains"] if c["progression"] else None,players=sum(n>=2 for n in observations.values())))
    score=report_score(total,coverage)
    rivals={}
    for day,tag,metrics in data.get("rivals",[]):
        if isinstance(metrics,list) and len(metrics)>2 and isinstance(metrics[2],(int,float)):
            rivals.setdefault(tag,[]).append((str(day),metrics[2]))
    leaders=[]
    if not player:
        tags={r[1] for r in snapshots}|{r[1] for r in donations}|{m["tag"] for _,w in wars for m in w.get("clan",{}).get("members",[]) if m.get("tag")}
        results=[(names.get(t,t),*report_totals(wars,snapshots,donations,t)) for t in sorted(tags)]
        for label,key,source in [("Étoiles","stars","wars"),("Progression","gains","progression"),("Dons","donated","donations")]:
            eligible=[(name,t[key]) for name,t,cv in results if cv[source] and t[key]>0]
            if eligible:
                best=max(v for _,v in eligible)
                leaders.append((label,", ".join(name for name,v in eligible if v==best),best))
    health=report_health(total,coverage)
    payload={"mode":mode,"start":str(start),"end":str(end-timedelta(days=1)),"player":player,"name":names.get(player,"Wars Team"),"sections":sections,"errors":errors,"metrics":{k:total[k] if coverage[src] else None for k,src in REPORT_METRICS.items() if src in sections},"coverage":{k:v for k,v in coverage.items() if k in sections},"groups":groups if "wars" in sections else [],"capital":[{k:m.get(k) for k in ("attacks","capitalResourcesLooted")} for m in capital] if "capital" in sections else [],"events":data.get("members",[]) if "members" in sections and not player else [],"monthly":monthly,"health":health if "strategy" in sections else None,"leaders":leaders if "strategy" in sections else [],"rivals":rivals if "rivals" in sections and not player else {}}
    import hashlib,json
    from flask import current_app
    from itsdangerous import URLSafeTimedSerializer
    signer=URLSafeTimedSerializer(current_app.secret_key,salt="report-archive-v1")
    archive_token=signer.dumps({"actor":session.get("username"),"payload":payload}) if not (mode=="player" and not player) else ""
    return page("""<div class="hero"><div class="eyebrow">V24 · RAPPORTS DU CLAN</div><h2>Centre des rapports</h2><p>Bilans issus des archives de Wars Team</p></div>{% if comparison %}<section><h2>Suivi mensuel du clan</h2><table><tr><th>Indicateur</th>{% for p in comparison %}<th>{{p.label}}{{" · en cours" if loop.last and start.month==today.month and start.year==today.year}}</th>{% endfor %}</tr><tr><th>Attaques utilisées</th>{% for p in comparison %}<td>{{("%.1f"|format(p.attacks)) ~ " %" if p.attacks is not none else "—"}} · {{p.used}}/{{p.capacity}} ({{p.wars}} guerres)</td>{% endfor %}</tr><tr><th>Participants moyens par raid</th>{% for p in comparison %}<td>{{p.raiders if p.raiders is not none else "—"}} ({{p.raids}} raids)</td>{% endfor %}</tr><tr><th>Niveaux de héros gagnés</th>{% for p in comparison %}<td>{{p.heroes if p.heroes is not none else "—"}} ({{p.players}} joueurs suivis)</td>{% endfor %}</tr></table><h3>Objectif du mois</h3>{% if goal_error %}<p>{{goal_error}}</p>{% elif month_goal %}{% set metric,target=month_goal %}{% set value=comparison[-1][metric] %}<p>{{goal_labels[metric]}} · cible {{target}}{{" %" if metric=="attacks"}} · {{ "Données insuffisantes" if value is none else "Atteint" if value >= target else "En progression" }}{% if value is not none %} ({{value|round(1)}}{{" %" if metric=="attacks"}}){% endif %}</p>{% else %}<p>Aucun objectif choisi.</p>{% endif %}{% if start.year==today.year and start.month==today.month %}<form method="post" action="/reports/month-goal"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="month" value="{{start}}"><label>Indicateur<select name="metric">{% for key,label in goal_labels.items() %}<option value="{{key}}" {% if month_goal and month_goal[0]==key %}selected{% endif %}>{{label}}</option>{% endfor %}</select></label><label>Cible<input name="target" type="number" min="1" required value="{{month_goal[1] if month_goal else 95}}"></label><button>Enregistrer l’objectif du clan</button></form>{% endif %}</section>{% endif %}<section><form method="get"><label>Type de rapport</label><select name="mode">{% for k,n in [('week','Hebdomadaire'),('month','Mensuel'),('year','Annuel'),('player','Individuel'),('custom','Personnalisé')] %}<option value="{{k}}" {% if mode==k %}selected{% endif %}>{{n}}</option>{% endfor %}</select><label>Date de référence (UTC)</label><input type="date" name="date" value="{{selected}}" max="{{today}}"><label>Joueur (rapport individuel)</label><select name="player"><option value="">Choisir un joueur</option>{% for t,n in names|dictsort(by='value') %}<option value="{{t}}" {% if player==t %}selected{% endif %}>{{n}} · {{t}}</option>{% endfor %}</select><label>Début personnalisé</label><input type="date" name="start" value="{{start}}"><label>Fin personnalisée</label><input type="date" name="end" value="{{last}}"><input type="hidden" name="configured" value="1">{% for k,label in categories.items() %}<label><input type="checkbox" name="section" value="{{k}}" {% if k in sections %}checked{% endif %}>{{label}}</label>{% endfor %}<button>Consulter</button></form></section>{% for e in errors %}<p class="warn">{{e}}</p>{% endfor %}{% if mode=='player' and not player %}<section>Choisis un joueur archivé.</section>{% else %}<section><h2>{{names.get(player,'Wars Team')}} · {{start}} au {{last}}</h2><p>Historique observé uniquement. Les périodes peuvent être incomplètes. Aucun relevé ne signifie pas zéro activité.</p><div class="cards">{% for label,key,source in [('Guerres terminées','wars','wars'),('Étoiles','stars','wars'),('Attaques manquées','missed','wars'),('Participation (%)','participation','wars'),('Niveaux gagnés','gains','progression'),('Dons observés','donated','donations'),('Dons reçus','received','donations')] %}{% if source in sections %}<div class="stat"><small>{{label}}</small><h2>{% if coverage[source] and total[key] is not none %}{{'%.1f'|format(total[key]) if total[key] is float else total[key]}}{% else %}Indisponible{% endif %}</h2></div>{% endif %}{% endfor %}</div><small>Couverture : {{coverage.wars}} guerres, {{coverage.progression}} intervalles de niveaux, {{coverage.donations}} intervalles de dons. Les gains entre relevés sont des minimums observés; les remises à zéro des dons peuvent masquer des gains.</small></section>{% if "wars" in sections %}<section><h2>GDC et CWL</h2><table><tr><th>Type</th><th>Guerres</th><th>V/D/N du clan</th><th>Étoiles</th><th>Attaques</th><th>Manquées</th></tr>{% for label,t,n in groups %}<tr><td>{{label}}</td>{% if n %}<td>{{t.wars}}</td><td>{{t.wins}} / {{t.losses}} / {{t.ties}}</td><td>{{t.stars}}</td><td>{{t.attacks}} / {{t.expected}}</td><td>{{t.missed}}</td>{% else %}<td colspan="5">Indisponible</td>{% endif %}</tr>{% endfor %}</table></section>{% endif %}{% if "capital" in sections %}<section><h2>Capitale</h2>{% if capital %}<p>Attaques observées : {{capital|sum(attribute='attacks')}}</p><p>Butin observé : {{capital|sum(attribute='capitalResourcesLooted')}}</p>{% else %}<p>Indisponible</p>{% endif %}</section>{% endif %}{% if not player and "members" in sections %}<section><h2>Mouvements du clan</h2>{% for event,n in events %}<p>{{event}} : {{n}}</p>{% else %}<p>Aucun événement archivé pour cette période.</p>{% endfor %}</section>{% endif %}{% if monthly %}<section><h2>Évolution annuelle</h2><table><tr><th>Mois</th><th>Étoiles</th><th>Progression</th><th>Dons</th></tr>{% for m,t,c in monthly %}<tr><td>{{m}}</td><td>{{t.stars if c.wars else '—'}}</td><td>{{t.gains if c.progression else '—'}}</td><td>{{t.donated if c.donations else '—'}}</td></tr>{% endfor %}</table></section>{% endif %}{% if not (mode=='player' and not player) %}{% if "strategy" in sections %}<section><h2>Analyse stratégique</h2><p>Score global observé : {{health if health is not none else "Indisponible"}} / 100</p><small>50 % participation, 30 % étoiles par attaque (sur 3), 20 % destruction moyenne. Minimum trois guerres et dix attaques. Indice de santé guerrière, pas de mesure des dons ou du développement.</small><h2>Participation</h2><p>Indice de participation : {{score if score is not none else 'Indisponible'}} / 100</p><small>Attaques réalisées / attendues, minimum trois guerres. Cet indice ne mesure pas toute la santé du clan.</small>{% if score is not none and score<90 %}<p>Examiner les attaques manquées et les disponibilités.</p>{% endif %}<h3>Chefs observés</h3>{% for label,name,v in leaders %}<p>{{label}} : {{name}} · {{v}}</p>{% endfor %}</section>{% endif %}{% if not player and "rivals" in sections %}<section><h2>Historique interclans</h2>{% for tag,pts in rivals.items() %}<h3>{{tag}}</h3>{% for day,v in pts[-12:] %}<p>{{day}} · {{v}} <progress value="{{v}}" max="{{pts|map(attribute=1)|max or 1}}"></progress></p>{% endfor %}{% if pts|length>1 %}<p>Évolution : {{pts[-1][1]-pts[0][1]}} trophées</p>{% endif %}{% else %}<p>Aucun relevé disponible.</p>{% endfor %}</section>{% endif %}<section class="report-controls"><form method="post" action="/reports/archive"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="snapshot" value="{{archive_token}}"><button>Archiver ce bilan</button></form><a href="/reports/archive">Archives des rapports</a><button type="button" onclick="window.print()">Imprimer / Enregistrer en PDF</button></section><style>@media print{nav,header,form,button,.report-controls,.wtm-bottom,.wtm-quick{display:none!important}body,main,section,.stat{background:white!important;color:black!important;box-shadow:none!important}h2,h3,p,small,td,th{color:black!important}}</style>{% endif %}{% endif %}""",comparison=comparison,month_goal=month_goal,goal_error=goal_error,goal_labels=MONTH_GOALS,mode=mode,selected=selected,today=today,start=start,last=end-timedelta(days=1),player=player,names=names,errors=errors,total=total,coverage=coverage,groups=groups,capital=capital,events=data.get("members",[]),monthly=monthly,score=score,rivals=rivals,leaders=leaders,categories=categories,sections=sections,health=health,archive_token=archive_token)


MONTH_GOALS={"attacks":"Utilisation des attaques (%)","raiders":"Participants moyens par raid","heroes":"Niveaux de héros gagnés"}

@app.post("/reports/month-goal")
@auth
def save_month_goal():
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    month=datetime.now(timezone.utc).date().replace(day=1)
    if request.form.get("month")!=str(month): abort(409)
    metric=request.form.get("metric","")
    target=request.form.get("target",type=int)
    if metric not in MONTH_GOALS or target is None or not 1<=target<=({"attacks":100,"raiders":50,"heroes":2147483647}[metric]): abort(400)
    try:
        with db() as conn:
            chief_tables(conn)
            conn.execute("INSERT INTO chief_month_targets VALUES(%s,%s,%s) ON CONFLICT(month) DO UPDATE SET metric=excluded.metric,target=excluded.target",(month,metric,target))
    except Exception: return page("<p>Enregistrement indisponible.</p>"),503
    return redirect("/reports?mode=month")

REPORT_METRICS={"wars":"wars","wins":"wars","losses":"wars","ties":"wars","attacks":"wars","expected":"wars","stars":"wars","missed":"wars","participation":"wars","average":"wars","gains":"progression","donated":"donations","received":"donations"}

def report_health(t,c):
    if c["wars"]<3 or t["attacks"]<10 or t["participation"] is None or t["average"] is None:
        return None
    clamp=lambda x:max(0,min(100,x))
    return round(.5*clamp(t["participation"])+.3*clamp(100*t["stars"]/(3*t["attacks"]))+.2*clamp(t["average"]),1)

def report_archive_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS report_snapshots (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(), author text NOT NULL, digest text UNIQUE NOT NULL, payload jsonb NOT NULL)")

@app.route("/reports/archive",methods=["GET","POST"])
@auth
def report_archive():
    import hashlib,json
    from flask import current_app
    from itsdangerous import URLSafeTimedSerializer,BadData
    from psycopg.types.json import Jsonb
    if request.method=="POST":
        if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
        token=request.form.get("snapshot","")
        if len(token)>500000: abort(413)
        try:
            signed=URLSafeTimedSerializer(current_app.secret_key,salt="report-archive-v1").loads(token,max_age=1800)
        except BadData: abort(400)
        if signed.get("actor")!=session.get("username"): abort(403)
        payload=signed["payload"]
        digest=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        with db() as conn:
            report_archive_init(conn)
            conn.execute("INSERT INTO report_snapshots(author,digest,payload) VALUES (%s,%s,%s) ON CONFLICT(digest) DO NOTHING",(session["username"],digest,Jsonb(payload)))
        return redirect("/reports/archive")
    with db() as conn:
        report_archive_init(conn)
        ident=request.args.get("id",type=int)
        if ident:
            item=conn.execute("SELECT id,created_at,author,payload FROM report_snapshots WHERE id=%s",(ident,)).fetchone()
            if not item: abort(404)
            return page("""<section><h2>Bilan archivé · {{item[3].name}}</h2><p>{{item[3].start}} au {{item[3].end}} · {{item[2]}}</p><pre style="white-space:pre-wrap;overflow-wrap:anywhere">{{item[3]|tojson(indent=2)}}</pre><button onclick="window.print()">Imprimer / PDF</button><p><a href="/reports/archive">Retour aux archives</a></p></section>""",item=item)
        rows=conn.execute("SELECT id,created_at,author,payload->>'name',payload->>'start',payload->>'end' FROM report_snapshots ORDER BY id DESC LIMIT 200").fetchall()
    return page("""<section><h2>Archives des rapports</h2><p>Bilans figés · 200 derniers affichés</p>{% for r in rows %}<p><a href="/reports/archive?id={{r[0]}}">{{r[3]}} · {{r[4]}} au {{r[5]}}</a> · {{r[2]}} · {{r[1]}}</p>{% else %}<p>Aucun bilan archivé.</p>{% endfor %}<a href="/reports">Retour aux rapports</a></section>""",rows=rows)

def rival_tag(raw):
    t=raw.strip().upper().lstrip("#")
    return "#"+t if re.fullmatch(r"[0289PYLQGRJCUV]{3,15}",t) else None

def rival_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS clan_favorites (tag text PRIMARY KEY, added_at timestamptz NOT NULL DEFAULT now())")

@app.post("/clan-compare/favorite")
@auth
def rival_favorite():
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    tag=rival_tag(request.form.get("tag",""))
    action=request.form.get("action")
    if not tag or tag==TAG or action not in ("add","remove"): abort(400)
    if action=="add":
        data,err=api("/clans/"+quote(tag,safe=""))
        if err or data.get("tag")!=tag: abort(400)
    with db() as conn:
        rival_init(conn)
        conn.execute("SELECT pg_advisory_xact_lock(217323)")
        if action=="add":
            conn.execute("INSERT INTO clan_favorites(tag) SELECT %s WHERE (SELECT count(*) FROM clan_favorites)<20 ON CONFLICT DO NOTHING",(tag,))
        else:
            conn.execute("DELETE FROM clan_favorites WHERE tag=%s",(tag,))
    return redirect("/clan-compare?tag="+quote(tag,safe=""))

def rival_summary(clan):
    members=clan.get("memberList")
    def total(key):
        return sum(m[key] for m in members) if members and all(isinstance(m.get(key),int) for m in members) else None
    wins,losses,ties=[clan.get(k) for k in ("warWins","warLosses","warTies")]
    rate=100*wins/(wins+losses+ties) if all(isinstance(x,int) for x in (wins,losses,ties)) and wins+losses+ties else None
    donated=total("donations")
    return [clan.get("clanLevel"),clan.get("members"),clan.get("clanPoints"),game_fr(clan.get("warLeague",{}).get("name")),wins,losses,ties,rate,clan.get("warWinStreak"),donated,total("donationsReceived"),donated/len(members) if donated is not None and members else None,clan.get("clanCapital",{}).get("capitalHallLevel"),clan.get("clanCapitalPoints"),clan.get("capitalLeague",{}).get("name")]

def rival_development(clan,profiles,limits):
    members=clan.get("memberList",[])
    rows=[profiles.get(m.get("tag")) for m in members]
    good=[p for p in rows if p]
    hdvs=[p["townHallLevel"] for p in good if isinstance(p.get("townHallLevel"),int)]
    scores={k:[] for k in ("heroes","troops","spells","heroEquipment")}
    distribution={}
    for h in hdvs: distribution[h]=distribution.get(h,0)+1
    for p in good:
        caps=limits.get(p.get("townHallLevel"),[])
        heroes={h.get("name"):h.get("level") for h in p.get("heroes",[]) if h.get("village")=="home"}
        if len(caps)==len(HERO_NAMES) and sum(caps)>0 and all(isinstance(heroes.get(n),int) for n in HERO_NAMES):
            scores["heroes"].append(100*sum(min(heroes[n],cap) for n,cap in zip(HERO_NAMES,caps))/sum(caps))
        for key in ("troops","spells","heroEquipment"):
            units=[u for u in p.get(key,[]) if u.get("village")=="home" and isinstance(u.get("level"),int) and isinstance(u.get("maxLevel"),int) and u["maxLevel"]>0]
            if units: scores[key].append(100*sum(min(u["level"],u["maxLevel"]) for u in units)/sum(u["maxLevel"] for u in units))
    return dict(count=len(good),total=len(members),hdv=sum(hdvs)/len(hdvs) if hdvs else None,hdv_count=len(hdvs),distribution=distribution,scores={k:(sum(v)/len(v) if v else None,len(v)) for k,v in scores.items()})

def rival_polygon(values):
    import math
    return " ".join(f"{160+v*math.sin(i*math.pi/3):.2f},{135-v*math.cos(i*math.pi/3):.2f}" for i,v in enumerate(values))

def rival_analysis(summaries):
    axes=[(2,"Trophées"),(4,"Victoires GDC"),(7,"Taux de victoire"),(11,"Dons par membre"),(13,"Trophées capitale"),(1,"Membres")]
    radar=[[] for s in summaries]
    edges=[]
    for i,label in axes:
        values=[s[i] if isinstance(s[i],(int,float)) else None for s in summaries]
        known=[v for v in values if v is not None]
        top=max(known) if known else 0
        for row,v in zip(radar,values): row.append(None if v is None else round(100*v/top,1) if top else 0)
        if values[0] is not None and all(v is not None for v in values):
            delta=values[0]-max(values[1:])
            edges.append(f"{label} : {'avance' if delta>0 else 'retard' if delta<0 else 'égalité'} ({delta:+.1f} face au meilleur rival)")
    return radar,edges

@app.route("/clan-compare")
@auth
def clan_compare():
    from datetime import timedelta
    raws=[request.args.get(k,"")[:16] for k in ("tag","tag2","tag3","tag4")]
    raw=raws[0]
    tags=list(dict.fromkeys(rival_tag(t) for t in raws if t))
    tag=tags[0] if tags else None
    period=request.args.get("period","30")
    days=int(period) if period in ("7","30","90","365") else 30
    history=[]; radar=[]; edges=[]
    colors=["#f5c96d","#ed8276","#83b9df","#dfabed","#c6a0e8"]
    errors=[]; favorites=[]; clans=[]; summaries=[]; development=[]
    try:
        with db() as conn:
            rival_init(conn)
            favorites=[r[0] for r in conn.execute("SELECT tag FROM clan_favorites ORDER BY added_at DESC LIMIT 20").fetchall()]
    except Exception: errors.append("Favoris temporairement indisponibles.")
    if tags and (None in tags or TAG in tags): errors.append("Choisir un tag valide différent de Wars Team.")
    elif tags:
        def fetch_clan(t): return t,api("/clans/"+quote(t,safe=""))
        with ThreadPoolExecutor(max_workers=5) as pool: results=list(pool.map(fetch_clan,[TAG]+tags))
        for t,(data,err) in results:
            if err or data.get("tag")!=t: errors.append("Clan indisponible : "+t)
            else: clans.append(data)
        if len(clans)>=2:
            summaries=[rival_summary(d) for d in clans]
            if request.args.get("detail")=="1" and len(clans)==2:
                tags=list(dict.fromkeys(m["tag"] for d in clans for m in d.get("memberList",[]) if rival_tag(m.get("tag",""))==m.get("tag")))[:100]
                def fetch(t):
                    p,e=api("/players/"+quote(t,safe=""))
                    return t,p if not e and p.get("tag")==t else None
                with ThreadPoolExecutor(max_workers=5) as pool: profiles=dict(pool.map(fetch,tags))
                limits=custom_limits()
                development=[rival_development(d,profiles,limits) for d in clans]
    labels=["Niveau du clan","Membres","Trophées","Ligue CWL","Victoires GDC","Défaites GDC","Égalités GDC","Taux de victoire (%)","Série de victoires","Dons actuels","Dons reçus","Dons par membre","HDV capitale","Trophées capitale","Ligue capitale"]
    if len(clans)>=2:
        try:
            from psycopg.types.json import Jsonb
            today=datetime.now(timezone.utc).date()
            with db() as conn:
                conn.execute("CREATE TABLE IF NOT EXISTS clan_daily_comparison (day date NOT NULL, tag text NOT NULL, metrics jsonb NOT NULL, PRIMARY KEY(day,tag))")
                for d,s in zip(clans,summaries):
                    conn.execute("INSERT INTO clan_daily_comparison(day,tag,metrics) VALUES (%s,%s,%s) ON CONFLICT(day,tag) DO NOTHING",(today,d["tag"],Jsonb(s)))
                history=conn.execute("SELECT day,tag,metrics FROM clan_daily_comparison WHERE tag=ANY(%s) AND day>=%s ORDER BY day,tag",([d["tag"] for d in clans],today-timedelta(days=days-1))).fetchall()
        except Exception: errors.append("Historique temporairement indisponible.")
        radar,edges=rival_analysis(summaries)
    series=[]
    for i,d in enumerate(clans):
        points=[(str(day),m[2]) for day,t,m in history if t==d["tag"] and isinstance(m,list) and len(m)>2 and isinstance(m[2],(int,float))]
        series.append(dict(name=d.get("name",d["tag"]),color=colors[i],points=points))
    return page("""<div class="hero"><div class="eyebrow">V23 · COMPARAISON DES CLANS</div><h2>Comparateur de clans</h2><p>Compare Wars Team avec un autre clan.</p></div><section><form method="get"><label for="rivalTag">Tag du clan</label><input id="rivalTag" name="tag" maxlength="16" value="{{raw}}" placeholder="#TAG" required>{% for v in raws[1:] %}<label>Clan supplémentaire (facultatif)</label><input name="tag{{loop.index+1}}" maxlength="16" value="{{v}}">{% endfor %}<label>Période historique</label><select name="period">{% for p in [7,30,90,365] %}<option value="{{p}}" {% if p==days %}selected{% endif %}>{{p}} jours</option>{% endfor %}</select><button>Comparer</button></form>{% for err in errors %}<p class="warn">{{err}}</p>{% endfor %}<h3>Clans favoris partagés</h3>{% for t in favorites %}<p><a href="/clan-compare?tag={{t|urlencode}}">{{t}}</a></p>{% else %}<p>Aucun favori.</p>{% endfor %}</section>{% if clans|length>=2 %}<div class="cards">{% for d in clans %}<section class="stat" style="text-align:center;border-color:{{'#907244' if loop.first else '#394457'}}"><h2>{{d.name}}</h2><p>{{d.tag}}</p></section>{% endfor %}</div><section>{% for rival in clans if rival.tag != own_tag %}{% set tag=rival.tag %}<form method="post" action="/clan-compare/favorite"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="tag" value="{{tag}}"><button name="action" value="{{'remove' if tag in favorites else 'add'}}">{{'Retirer des favoris' if tag in favorites else 'Ajouter aux favoris (maximum 20)'}} · {{rival.name}}</button></form>{% endfor %}<h2>Statistiques générales et performances</h2><table><thead><tr><th>Indicateur</th>{% for d in clans %}<th>{{d.name}}</th>{% endfor %}</tr></thead><tbody>{% for label in labels %}{% set i=loop.index0 %}<tr><td>{{label}}</td>{% for s in summaries %}<td>{{'Indisponible' if s[i] is none else ('%.1f'|format(s[i]) if s[i] is float else s[i])}}</td>{% endfor %}</tr>{% endfor %}</tbody></table><small>Les dons représentent les compteurs actuels des membres. Les statistiques de guerre privées peuvent être indisponibles.</small></section><section><h2>Analyse stratégique</h2><p>Échelles relatives au meilleur clan sélectionné, sans score global. Les données manquantes ne sont pas notées.</p><svg viewBox="0 0 320 280" style="width:100%;max-width:480px" role="img" aria-label="Radar comparatif">{% for ring in [25,50,75,100] %}<polygon points="{{radar_polygon([ring,ring,ring,ring,ring,ring])}}" fill="none" stroke="#394457"/>{% endfor %}{% for row in radar %}{% if none not in row %}<polygon points="{{radar_polygon(row)}}" fill="{{colors[loop.index0]}}" fill-opacity=".12" stroke="{{colors[loop.index0]}}" stroke-width="2"/>{% endif %}{% endfor %}<g fill="#e9e1d2" font-size="10" text-anchor="middle"><text x="160" y="20">Trophées</text><text x="268" y="76">Victoires</text><text x="268" y="192">Taux victoire</text><text x="160" y="250">Dons/membre</text><text x="52" y="192">Capitale</text><text x="52" y="76">Membres</text></g></svg>{% for d in clans %}<p style="color:{{colors[loop.index0]}}">{{d.name}}{% if none in radar[loop.index0] %} · radar incomplet{% endif %}</p>{% endfor %}<h3>Écarts de Wars Team</h3>{% for e in edges %}<p>{{e}}</p>{% else %}<p>Pas assez de données comparables.</p>{% endfor %}</section><section><h2>Historique des trophées · {{days}} jours</h2><svg viewBox="0 0 600 220" style="width:100%;max-width:800px" id="rivalHistory" role="img" aria-label="Historique des trophées"></svg><script>(()=>{const s={{series|tojson}},svg=document.getElementById("rivalHistory"),ns="http://www.w3.org/2000/svg",all=s.flatMap(x=>x.points);if(!all.length)return;const ts=all.map(p=>Date.parse(p[0])),vs=all.map(p=>p[1]),lo=Math.min(...ts),hi=Math.max(...ts),mn=Math.min(...vs),mx=Math.max(...vs);for(const r of s){const pts=r.points.map(p=>[30+540*(Date.parse(p[0])-lo)/Math.max(1,hi-lo),190-160*(p[1]-mn)/Math.max(1,mx-mn)]);const line=document.createElementNS(ns,"polyline");line.setAttribute("points",pts.map(p=>p.join(",")).join(" "));line.setAttribute("fill","none");line.setAttribute("stroke",r.color);line.setAttribute("stroke-width","2");svg.append(line);for(const p of pts){const dot=document.createElementNS(ns,"circle");dot.setAttribute("cx",p[0]);dot.setAttribute("cy",p[1]);dot.setAttribute("r",3);dot.setAttribute("fill",r.color);svg.append(dot)}}})();</script>{% for s in series %}<p style="color:{{s.color}}">{{s.name}} · {{s.points|length}} relevés{% if s.points|length>=2 %} · évolution {{s.points[-1][1]-s.points[0][1]}} trophées{% endif %}</p>{% endfor %}<small>Relevés quotidiens lors des consultations, sans collecte garantie hors ligne.</small></section>{% if clans|length==2 %}<section><h2>Développement des joueurs</h2><form method="get"><input type="hidden" name="tag" value="{{tag}}"><button name="detail" value="1">Analyser les profils (jusqu’à 100 joueurs)</button></form>{% if development %}<table><tr><th>Indicateur</th>{% for d in clans %}<th>{{d.name}}</th>{% endfor %}</tr><tr><td>Profils disponibles</td>{% for d in development %}<td>{{d.count}} / {{d.total}}</td>{% endfor %}</tr><tr><td>HDV moyen</td>{% for d in development %}<td>{{'%.1f'|format(d.hdv) if d.hdv is not none else 'Indisponible'}} ({{d.hdv_count}} profils)</td>{% endfor %}</tr>{% for k,label in [('heroes','Héros'),('troops','Troupes'),('spells','Sorts'),('heroEquipment','Équipements')] %}<tr><td>{{label}}</td>{% for d in development %}<td>{{'%.1f %%'|format(d.scores[k][0]) if d.scores[k][0] is not none else 'Indisponible'}} ({{d.scores[k][1]}} profils)</td>{% endfor %}</tr>{% endfor %}</table><h3>Répartition HDV</h3>{% for d in development %}<h4>{{clans[loop.index0].name}}</h4>{% for h,n in d.distribution|dictsort(reverse=true) %}<p>HDV {{h}} · {{n}} <progress value="{{n}}" max="{{d.total or 1}}"></progress></p>{% endfor %}{% endfor %}<small>Héros : mêmes barèmes HDV pour les deux clans. Autres unités : maximum fourni par Supercell, pas nécessairement celui de l’HDV. Seuls les profils exploitables sont comptés.</small>{% endif %}</section>{% endif %}{% endif %}""",raw=raw[:16],tag=tag,errors=errors,favorites=favorites,clans=clans,summaries=summaries,labels=labels,development=development,raws=raws,days=days,own_tag=TAG,radar=radar,edges=edges,colors=colors,series=series,radar_polygon=rival_polygon)

@app.route("/compare")
@auth
def compare():
    from datetime import date,timedelta
    clan,e=api(clanpath())
    members=sorted(clan.get("memberList",[]),key=lambda m:m.get("name","").casefold())
    allowed={m["tag"] for m in members}
    keys=("a","b","c","d","e")
    selected=[request.args.get(k,"") for k in keys]
    tags=list(dict.fromkeys(t for t in selected if t in allowed))
    errors=[]
    if any(selected) and (len(tags)<2 or len(tags)!=len([t for t in selected if t])):
        errors.append("Choisir 2 à 5 joueurs distincts du clan.")
        tags=[]
    today=datetime.now(timezone.utc).date()
    cutoff=today-timedelta(days=29)
    month=request.args.get("month",today.strftime("%Y-%m"))
    try:
        start=date.fromisoformat(month+"-01")
        end=date(start.year+(start.month==12),start.month%12+1,1)
    except (ValueError,OverflowError): abort(400)
    profiles=[]
    limits=custom_limits()
    def fetch(tag):
        return tag,api("/players/"+quote(tag,safe=""))
    with ThreadPoolExecutor(max_workers=5) as pool:
        for tag,(d,err) in pool.map(fetch,tags):
            if err:
                errors.append("Profil indisponible : "+tag)
                continue
            heroes={h.get("name"):h.get("level") for h in d.get("heroes",[]) if h.get("village")=="home"}
            caps=limits.get(d.get("townHallLevel"),[])
            gaps=[dict(name=n,level=heroes.get(n),cap=cap,missing=max(0,cap-heroes[n]) if isinstance(heroes.get(n),int) else None) for n,cap in zip(HERO_NAMES,caps)]
            development=100*sum(min(h["level"],h["cap"]) for h in gaps)/sum(caps) if len(gaps)==len(HERO_NAMES) and sum(caps)>0 and all(h["missing"] is not None for h in gaps) else None
            profiles.append(dict(tag=tag,name=d.get("name",tag),hdv=d.get("townHallLevel"),heroes=gaps,development=development,donated=d.get("donations"),received=d.get("donationsReceived"),war=None,cwl=None,reliability=None,gains=None,availability="Non confirmée",score=None))
    bytag={p["tag"]:p for p in profiles}
    stats={}
    if bytag:
        try:
            with db() as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                for source,sql,args in [
                    ("wars","SELECT kind,payload FROM war_archive WHERE month=%s AND payload->>'state'='warEnded'",(month,)),
                    ("progress","SELECT tag,day,levels FROM player_daily WHERE tag=ANY(%s) AND day<=%s ORDER BY tag,day",(list(bytag),today)),
                    ("absence","SELECT tag,status FROM member_absences WHERE tag=ANY(%s) AND start_day<%s AND end_day>=%s",(list(bytag),end,start))]:
                    try:
                        with conn.transaction():
                            records=conn.execute(sql,args).fetchall()
                        if source=="wars":
                            for kind,w in records:
                                if kind not in ("war","cwl"): continue
                                for m in w.get("clan",{}).get("members",[]):
                                    tag=m.get("tag")
                                    if tag not in bytag: continue
                                    s=stats.setdefault((tag,kind),dict(used=0,expected=0,stars=0,wars=0,full=0))
                                    attacks=m.get("attacks",[])
                                    expected=w.get("attacksPerMember",1 if kind=="cwl" else 2)
                                    s["used"]+=len(attacks); s["expected"]+=expected
                                    s["stars"]+=sum(a.get("stars",0) for a in attacks)
                                    s["wars"]+=1; s["full"]+=int(len(attacks)>=expected)
                        elif source=="progress":
                            previous={}
                            for tag,day,levels in records:
                                if not isinstance(levels,dict): continue
                                if tag in previous and day>=cutoff:
                                    old=previous[tag]
                                    bytag[tag]["gains"]=(bytag[tag]["gains"] or 0)+sum(max(0,v-old[k]) for k,v in levels.items() if k in old and isinstance(v,int) and isinstance(old[k],int))
                                previous[tag]=levels
                        else:
                            for tag,status in records:
                                if status=="absent": bytag[tag]["availability"]="Absence déclarée"
                                elif status=="available" and bytag[tag]["availability"]!="Absence déclarée": bytag[tag]["availability"]="Disponibilité partielle ou déclarée"
                    except Exception: errors.append("Source historique indisponible : "+source)
        except Exception: errors.append("Archives indisponibles.")
    for p in profiles:
        combined=[stats[(p["tag"],k)] for k in ("war","cwl") if (p["tag"],k) in stats]
        for k in ("war","cwl"):
            s=stats.get((p["tag"],k))
            if s: p[k]=dict(s,average=s["stars"]/s["used"] if s["used"] else None,missed=max(0,s["expected"]-s["used"]))
        wars=sum(s["wars"] for s in combined)
        used=sum(s["used"] for s in combined)
        expected=sum(s["expected"] for s in combined)
        if wars: p["reliability"]=100*sum(s["full"] for s in combined)/wars
        if wars>=3 and used and expected and p["availability"]!="Absence déclarée":
            p["score"]=round(40*min(1,used/expected)+40*sum(s["stars"] for s in combined)/(3*used)+0.2*p["reliability"],1)
        p["ratio"]=p["donated"]/p["received"] if isinstance(p["donated"],int) and p["received"] else None
    metrics=[("development","Héros"),("war","GDC"),("cwl","CWL"),("reliability","Fiabilité"),("donated","Dons"),("gains","Progression")]
    maxima={k:max((p[k] for p in profiles if isinstance(p[k],(int,float))),default=0) for k in ("donated","gains")}
    for p in profiles:
        p["values"]=[p["development"],p["war"]["average"]*100/3 if p["war"] and p["war"]["average"] is not None else None,p["cwl"]["average"]*100/3 if p["cwl"] and p["cwl"]["average"] is not None else None,p["reliability"],100*p["donated"]/maxima["donated"] if p["donated"] is not None and maxima["donated"] else (0 if p["donated"]==0 else None),100*p["gains"]/maxima["gains"] if p["gains"] is not None and maxima["gains"] else (0 if p["gains"]==0 else None)]
    best=[max((p["values"][i] for p in profiles if p["values"][i] is not None),default=None) for i in range(6)]
    return page("""<div class="hero"><div class="eyebrow">V21.4 · COMPARATEUR DE JOUEURS</div><h2>Comparateur stratégique</h2><p>2 à 5 joueurs · six axes</p></div><p class="warn">{{e or ""}} {{errors|join(" · ")}}</p><section><form method="get">{% for key,chosen in pairs %}<label>Joueur {{loop.index}}<select name="{{key}}" {% if loop.index<=2 %}required{% endif %}><option value="">Choisir</option>{% for m in members %}<option value="{{m.tag}}" {% if m.tag==chosen %}selected{% endif %}>{{m.name}}</option>{% endfor %}</select></label>{% endfor %}<label>Mois GDC/CWL et disponibilités<input type="month" name="month" value="{{month}}"></label><button>Comparer</button></form></section>{% if profiles %}<section><h2>Radar multicritère</h2><svg id="compare-radar" viewBox="0 0 360 320" style="width:100%;max-width:520px" role="img" aria-label="Radar comparatif des six critères"></svg><script>(()=>{const svg=document.getElementById("compare-radar"),data={{profiles|tojson}},labels=["Héros","GDC","CWL","Fiabilité","Dons","Progression"],colors=["#f5c96d","#60a5fa","#d0a2ef","#d48cde","#ef8b70"],ns="http://www.w3.org/2000/svg";const point=(i,v)=>[180+100*v*Math.sin(i*Math.PI/3),155-100*v*Math.cos(i*Math.PI/3)];function add(tag,attrs){const el=document.createElementNS(ns,tag);Object.entries(attrs).forEach(([k,v])=>el.setAttribute(k,v));svg.appendChild(el);return el}for(const s of [.25,.5,.75,1])add("polygon",{points:labels.map((_,i)=>point(i,s).join(",")).join(" "),fill:"none",stroke:"#80796f","stroke-opacity":.5});labels.forEach((l,i)=>{const [x,y]=point(i,1.35);add("text",{x,y,fill:"currentColor","text-anchor":"middle","font-size":11}).textContent=l});data.forEach((p,j)=>{const color=colors[j];if(p.values.every(v=>v!==null))add("polygon",{points:p.values.map((v,i)=>point(i,Math.max(0,Math.min(100,v))/100).join(",")).join(" "),fill:color,"fill-opacity":.12,stroke:color,"stroke-width":2});p.values.forEach((v,i)=>{if(v!==null){const [cx,cy]=point(i,Math.max(0,Math.min(100,v))/100);add("circle",{cx,cy,r:4,fill:color})}});add("text",{x:8,y:14+j*13,fill:color,"font-size":11}).textContent=p.name})})();</script><p>Héros et fiabilité en pourcentage, GDC/CWL selon étoiles moyennes sur 3, dons actuels et gains sur 30 jours normalisés au meilleur joueur sélectionné. Une donnée manquante laisse un axe vide.</p><div style="overflow-x:auto"><table><tr><th>Critère</th>{% for p in profiles %}<th>{{p.name}}</th>{% endfor %}</tr>{% for k,label in metrics %}{% set i=loop.index0 %}<tr><th>{{label}}</th>{% for p in profiles %}<td>{% if p["values"][i] is not none %}{% if p["values"][i]==best[i] %}<strong style="color:#f5c96d">★ {% endif %}{{"%.1f"|format(p["values"][i])}} %{% if p["values"][i]==best[i] %}</strong>{% endif %}{% else %}—{% endif %}</td>{% endfor %}</tr>{% endfor %}</table></div></section><div class="strategic">{% for p in profiles %}<article><h2>{{p.name}}</h2><p>HDV {{p.hdv}} · Dons {{p.donated if p.donated is not none else "—"}} · Reçus {{p.received if p.received is not none else "—"}} · Ratio {{"%.2f"|format(p.ratio) if p.ratio is not none else "—"}}</p><p>Progression 30 jours : {{p.gains if p.gains is not none else "—"}}</p>{% for h in p.heroes %}<p>{{h.name|jeu_fr}} · {{h.level if h.level is not none else "—"}} / {{h.cap}} · Manquants {{h.missing if h.missing is not none else "—"}}</p>{% endfor %}{% for k in ["war","cwl"] %}<h3>{{"GDC" if k=="war" else "CWL"}}</h3>{% if p[k] %}<p>{{p[k].wars}} guerres · {{p[k].stars}} étoiles · {{p[k].used}} attaques · {{p[k].missed}} manquées</p>{% else %}<p>Historique absent</p>{% endif %}{% endfor %}<h3>Aide CWL</h3><p>{{p.availability}} · Score {{"%.1f"|format(p.score) if p.score is not none else "—"}}</p></article>{% endfor %}</div><p>Score indicatif : 40 % participation, 40 % étoiles moyennes, 20 % fiabilité, minimum 3 guerres archivées. Une absence déclarée exclut le score. Une disponibilité déclarée ne garantit pas toute la période. Aucun changement des équipes enregistrées.</p>{% endif %}""",e=e,errors=errors,members=members,pairs=list(zip(keys,selected)),profiles=profiles,month=month,metrics=metrics,best=best)


# Temporary observation archive: survives requests, not process restarts.
monthly_observed={}
def db():
    import psycopg
    return psycopg.connect(os.environ["DATABASE_URL"],connect_timeout=8)
def archive_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS war_archive (kind text, end_time text, opponent text, month text NOT NULL, payload jsonb NOT NULL, PRIMARY KEY(kind,end_time,opponent))")
def archive_save(key,month,w):
    from psycopg.types.json import Jsonb
    with db() as conn:
        archive_init(conn)
        conn.execute("INSERT INTO war_archive VALUES (%s,%s,%s,%s,%s) ON CONFLICT(kind,end_time,opponent) DO UPDATE SET payload=EXCLUDED.payload,month=EXCLUDED.month WHERE war_archive.payload->>'state' <> 'warEnded'",(*key,month,Jsonb(w)))
def archive_read(kind,month):
    with db() as conn:
        archive_init(conn)
        return [r[0] for r in conn.execute("SELECT payload FROM war_archive WHERE kind=%s AND month=%s",(kind,month)).fetchall()]

def database_indexes(conn):
    for statement in ("CREATE INDEX IF NOT EXISTS wt_war_month_kind ON war_archive(month,kind)", "CREATE INDEX IF NOT EXISTS wt_daily_tag_day ON player_daily(tag,day)", "CREATE INDEX IF NOT EXISTS wt_donation_tag_time ON donation_observations(tag,observed_at)"):
        with conn.transaction():
            conn.execute(statement)

def observe_war(w,kind,season=None):
    if w.get("state") not in ("inWar","warEnded"): return
    a,b=w.get("clan",{}),w.get("opponent",{})
    if b.get("tag")==TAG: a,b=b,a
    if a.get("tag")!=TAG or not w.get("endTime"): return
    end=w["endTime"]
    month=season if season and re.fullmatch(r"[0-9]{4}-[0-9]{2}",season) else end[:4]+"-"+end[4:6]
    key=(kind,end,b.get("tag",""))
    previous=monthly_observed.get(key)
    if previous and previous[1].get("state")=="warEnded":
        if os.environ.get("DATABASE_URL"):
            try: archive_save(key,previous[0],previous[1])
            except Exception: app.logger.warning("War archive retry failed")
        return
    monthly_observed[key]=(month,dict(w,clan=a,opponent=b))
    if os.environ.get("DATABASE_URL"):
        try: archive_save(key,month,monthly_observed[key][1])
        except Exception: app.logger.warning("War archive write failed")

@app.route("/monthly")
@auth
def monthly():
    from datetime import datetime, timezone
    kind=request.args.get("kind","cwl")
    if kind not in ("cwl","war"): kind="cwl"
    current=datetime.now(timezone.utc).strftime("%Y-%m")
    month=request.args.get("month",current)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}",month): month=current
    errors=[]
    w,e=api(clanpath("/currentwar"))
    if e: errors.append("Guerre classique : "+e)
    else: observe_war(w,"war")
    group,e=api(clanpath("/currentwar/leaguegroup"))
    if e:
        if kind=="cwl": errors.append("CWL : "+e)
    elif kind=="cwl":
        tags=list(dict.fromkeys(t for r in group.get("rounds",[]) for t in r.get("warTags",[]) if t!="#0"))
        def fetch(t): return api("/clanwarleagues/wars/"+quote(t,safe=""))
        with ThreadPoolExecutor(max_workers=8) as pool:
            for w,err in pool.map(fetch,tags):
                if err: errors.append(err)
                else: observe_war(w,"cwl",group.get("season"))
    from datetime import date,timedelta
    try: first=date.fromisoformat(month+"-01")
    except ValueError: first=date.fromisoformat(current+"-01");month=current
    previous=(first-timedelta(days=1)).strftime("%Y-%m") if first.year>1 or first.month>1 else month
    compare=request.args.get("compare",previous)
    try: date.fromisoformat(compare+"-01")
    except ValueError: compare=previous
    def load(period):
        merged={(w.get("endTime"),w.get("opponent",{}).get("tag")):w for (k,_,_), (m,w) in list(monthly_observed.items()) if k==kind and m==period}
        durable=False
        try:
            for w in archive_read(kind,period):
                key=(w.get("endTime"),w.get("opponent",{}).get("tag"))
                if key not in merged or w.get("state")=="warEnded": merged[key]=w
            durable=True
        except Exception: errors.append("Archives permanentes indisponibles.")
        return list(merged.values()),durable
    def aggregate(records):
        stats={}
        for w in records:
            for m in w.get("clan",{}).get("members",[]):
                p=stats.setdefault(m["tag"],dict(tag=m["tag"],name=m.get("name",""),attacks=0,stars=0,damage=0,missed=0,triples=0))
                attacks=m.get("attacks",[])
                p["attacks"]+=len(attacks)
                p["stars"]+=sum(a.get("stars",0) for a in attacks)
                p["damage"]+=sum(a.get("destructionPercentage",0) for a in attacks)
                p["triples"]+=sum(a.get("stars")==3 for a in attacks)
                if w.get("state")=="warEnded": p["missed"]+=max(0,w.get("attacksPerMember",1 if kind=="cwl" else 2)-len(attacks))
        for p in stats.values():
            n=p["attacks"]
            p["average"]=p["stars"]/n if n else None
            p["percent"]=p["damage"]/n if n else None
            p["rate"]=100*p["triples"]/n if n else None
        return stats
    def summary(stats):
        n=sum(p["attacks"] for p in stats.values())
        stars=sum(p["stars"] for p in stats.values())
        triples=sum(p["triples"] for p in stats.values())
        return dict(attacks=n,stars=stars,triples=triples,percent=sum(p["damage"] for p in stats.values())/n if n else None,rate=100*triples/n if n else None,average=stars/n if n else None,missed=sum(p["missed"] for p in stats.values()))
    records,durable=load(month)
    older,old_durable=load(compare)
    stats=aggregate(records);old=aggregate(older)
    rows=sorted(stats.values(),key=lambda p:(-p["stars"],-p["damage"],p["name"].casefold()))
    for p in rows:
        q=old.get(p["tag"])
        p["delta"]=p["percent"]-q["percent"] if q and q["percent"] is not None and p["percent"] is not None else None
    podium=[p for p in rows if p["attacks"]][:3]
    metrics=[("stars","Étoiles"),("percent","Destruction moyenne (%)"),("average","Étoiles / attaque"),("attacks","Attaques"),("triples","3 étoiles"),("rate","Taux de 3 étoiles (%)"),("missed","Manquées")]
    return page("""<style>.mp-podium{display:flex;gap:12px;align-items:stretch;margin:16px 0}.mp-medal{flex:1;min-width:0;background:linear-gradient(145deg,#2f2e2b,#2e2c2a);border:1px solid #caa254;border-radius:12px;padding:16px;text-align:center;overflow-wrap:anywhere}.mp-medal:nth-child(2){border-color:#cfc6b8}.mp-medal:nth-child(3){border-color:#a18049}.mp-medal strong{font-size:28px;color:#f5c96d}.mp-chart{display:grid;gap:9px}.mp-track{height:9px;background:#46433e;border-radius:8px;overflow:hidden}.mp-fill{height:100%;background:#caa254}.mp-table{overflow-x:auto}.mp-table table{min-width:760px}.mp-table tr[hidden]{display:none}.mp-tools{display:flex;gap:8px;flex-wrap:wrap}.mp-tools input,.mp-tools select{margin:0}@media(max-width:650px){.mp-medal{padding:8px}.mp-medal strong{font-size:21px}}</style><div class="hero"><div class="eyebrow">V16.4 · PERFORMANCES MENSUELLES</div><h2>Performances mensuelles</h2><p>Classements individuels et évolution</p></div><section><form method="get" class="filters"><label>Mode<select name="kind"><option value="cwl" {% if kind=='cwl' %}selected{% endif %}>Ligue CWL</option><option value="war" {% if kind=='war' %}selected{% endif %}>Guerres classiques</option></select></label><label>Mois<input type="month" name="month" value="{{month}}" required></label><label>Comparer avec<input type="month" name="compare" value="{{compare}}" required></label><button>Afficher</button></form><p>{{records|length}} guerre(s) observée(s), dont {{finished}} terminée(s). {% if durable %}Archives connectées.{% else %}Historique temporaire.{% endif %}</p>{% for e in errors|unique %}<p class="warn">{{e}}</p>{% endfor %}</section><div class="cards">{% for key,label in metrics %}<div class="stat">{{label}}<h2>{{'%.1f'|format(totals[key]) if totals[key] is not none and key in ['percent','average','rate'] else totals[key] if totals[key] is not none else '—'}}</h2></div>{% endfor %}</div><section><h2>Podium · étoiles cumulées</h2><div class="mp-podium">{% for p in podium %}<article class="mp-medal"><strong>{{['♛','②','③'][loop.index0]}}</strong><h3>{{p.name}}</h3><strong>{{p.stars}} ★</strong><p>{{p.triples}} triples · {{p.attacks}} attaques</p></article>{% else %}<p>Aucune attaque observée.</p>{% endfor %}</div></section><section><h2>Comparaison des mois</h2><div class="mp-table"><table><tr><th>Indicateur</th><th>{{month}}</th><th>{{compare}}</th><th>Écart</th></tr>{% for k,label in metrics %}<tr><td>{{label}}</td><td>{{'%.1f'|format(totals[k]) if records and totals[k] is not none else '—'}}</td><td>{{'%.1f'|format(prior[k]) if older and prior[k] is not none else '—'}}</td><td>{{'%+.1f'|format(totals[k]-prior[k]) if records and older and totals[k] is not none and prior[k] is not none else '—'}}</td></tr>{% endfor %}</table></div><small>{{older|length}} guerre(s) observée(s) pour le mois comparé. Les écarts de taux sont en points de pourcentage. Les périodes peuvent avoir une couverture différente.</small></section><section><h2>Classement et graphique interactif</h2><div class="mp-tools"><input id="mp-search" placeholder="Rechercher un joueur"><select id="mp-metric">{% for k,label in metrics %}<option value="{{k}}">{{label}}</option>{% endfor %}</select></div><div id="mp-chart" class="mp-chart"></div><div class="mp-table"><table><thead><tr><th>Rang</th><th>Joueur</th><th>Attaques</th><th>Étoiles</th><th>Destruction</th><th>★ / attaque</th><th>3 étoiles</th><th>Taux 3★</th><th>Manquées</th><th>Écart destruction (pts)</th></tr></thead><tbody id="mp-rows">{% for p in rows %}<tr data-name="{{p.name}}" {% for k,label in metrics %}data-{{k}}="{{p[k] if p[k] is not none else -1}}"{% endfor %}><td>{{loop.index}}</td><td>{{p.name}}</td><td>{{p.attacks}}</td><td>{{p.stars}}</td><td>{{'%.1f'|format(p.percent) if p.percent is not none else '—'}}</td><td>{{'%.2f'|format(p.average) if p.average is not none else '—'}}</td><td>{{p.triples}}</td><td>{{'%.1f'|format(p.rate) if p.rate is not none else '—'}}</td><td>{{p.missed}}</td><td>{{'%+.1f'|format(p.delta) if p.delta is not none else '—'}}</td></tr>{% endfor %}</tbody></table></div></section><small>Étoiles individuelles cumulées, distinctes du score officiel du clan. Guerres classiques par mois de fin UTC, CWL par saison. Les guerres en cours sont provisoires; seules les guerres terminées comptent pour les attaques manquées.</small><script>(()=>{const body=document.getElementById('mp-rows'),rows=Array.from(body.rows),metric=document.getElementById('mp-metric'),search=document.getElementById('mp-search'),chart=document.getElementById('mp-chart');function update(){const k=metric.value;rows.sort((a,b)=>Number(b.dataset[k])-Number(a.dataset[k]));const visible=rows.filter(r=>r.dataset.name.toLowerCase().includes(search.value.toLowerCase()));rows.forEach((r,i)=>{r.cells[0].textContent=i+1;r.hidden=!visible.includes(r);body.appendChild(r)});chart.replaceChildren();const max=['percent','rate'].includes(k)?100:k==='average'?3:Math.max(1,...visible.map(r=>Number(r.dataset[k])));visible.filter(r=>Number(r.dataset[k])>=0).slice(0,10).forEach(r=>{const v=Number(r.dataset[k]),box=document.createElement('div'),label=document.createElement('div'),track=document.createElement('div'),fill=document.createElement('div');label.textContent=r.dataset.name+' · '+v.toLocaleString('fr-CA',{maximumFractionDigits:2});track.className='mp-track';fill.className='mp-fill';fill.style.width=Math.min(100,100*v/max)+'%';track.append(fill);box.append(label,track);chart.append(box)})}metric.onchange=update;search.oninput=update;update()})()</script>""",kind=kind,month=month,compare=compare,records=records,older=older,durable=durable,errors=errors,finished=sum(w.get("state")=="warEnded" for w in records),rows=rows,podium=podium,metrics=metrics,totals=summary(stats),prior=summary(old))

_progress_lock=threading.Lock()
_progress_last=0
_progress_running=False
_progress_pool=ThreadPoolExecutor(max_workers=1)

def fresh_profile(p):
    entry=cache.get("/players/"+quote(p.get("tag",""),safe=""))
    return bool(entry and entry[1] is p and time.monotonic()-entry[0]<900 and isinstance(p.get("townHallLevel"),int) and all(isinstance(p.get(k),list) for k in ("heroes","troops","spells")))

def auto_progress_save(profiles):
    global _progress_last,_progress_running
    try:
        from psycopg.types.json import Jsonb
        today=datetime.now(timezone.utc).date()
        with db() as conn:
            progression_init(conn)
            for p in profiles:
                if not fresh_profile(p): continue
                conn.execute("INSERT INTO player_daily VALUES (%s,%s,%s,%s) ON CONFLICT(day,tag) DO UPDATE SET name=EXCLUDED.name,levels=player_daily.levels || EXCLUDED.levels WHERE NOT EXISTS (SELECT 1 FROM jsonb_each_text(EXCLUDED.levels) AS incoming(k,v) WHERE player_daily.levels ? incoming.k AND (player_daily.levels->>incoming.k)::integer > incoming.v::integer)",(today,p["tag"],p.get("name",""),Jsonb(player_levels(p))))
        with _progress_lock: _progress_last=time.monotonic()
    except Exception:
        app.logger.warning("Automatic progression snapshot failed")
    finally:
        with _progress_lock: _progress_running=False

def queue_progress(profiles):
    global _progress_running
    valid=[p for p,e in profiles if not e and p.get("tag") and player_levels(p) and (entry:=cache.get("/players/"+quote(p["tag"],safe=""))) and entry[1] is p and time.monotonic()-entry[0]<900]
    if not valid: return
    with _progress_lock:
        if _progress_running or (_progress_last and time.monotonic()-_progress_last<900): return
        _progress_running=True
        _progress_pool.submit(auto_progress_save,valid)

def progression_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS player_daily (day date NOT NULL, tag text NOT NULL, name text NOT NULL, levels jsonb NOT NULL, PRIMARY KEY(day,tag))")

def player_levels(p):
    levels={}
    if isinstance(p.get("townHallLevel"),int): levels["HDV"]=p["townHallLevel"]
    for group in ("heroes","troops","spells","heroEquipment"):
        for item in p.get(group,[]):
            if isinstance(item.get("level"),int) and item.get("name"):
                levels[group+"|"+item.get("village","home")+"|"+item["name"]]=item["level"]
    return levels

@app.route("/progression",methods=["GET","POST"])
@auth
def progression():
    from datetime import datetime, timezone, timedelta
    from psycopg.types.json import Jsonb
    today=datetime.now(timezone.utc).date()
    period=request.values.get("period","30")
    if period not in ("7","30","90","365"): period="30"
    errors=[]
    rows=[]
    saved=0
    selected=request.values.get("player","")
    unit=request.values.get("unit","")
    detail=None
    categories={"HDV":"HDV","heroes":"Héros","troops":"Troupes","spells":"Sorts","heroEquipment":"Équipements"}
    totals={k:0 for k in categories}
    try:
        if request.method=="POST":
            if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
            clan,e=api(clanpath())
            if e: errors.append(e)
            else:
                def fetch_member(m):
                    return api("/players/"+quote(m["tag"],safe=""))
                with ThreadPoolExecutor(max_workers=5) as pool:
                    profiles=list(pool.map(fetch_member,clan.get("memberList",[])))
                with db() as conn:
                    progression_init(conn)
                    for p,e in profiles:
                        if e: errors.append(e); continue
                        levels=player_levels(p)
                        if not levels or not p.get("tag") or not fresh_profile(p): continue
                        conn.execute("INSERT INTO player_daily VALUES (%s,%s,%s,%s) ON CONFLICT(day,tag) DO UPDATE SET name=EXCLUDED.name,levels=player_daily.levels || EXCLUDED.levels WHERE NOT EXISTS (SELECT 1 FROM jsonb_each_text(EXCLUDED.levels) AS incoming(k,v) WHERE player_daily.levels ? incoming.k AND (player_daily.levels->>incoming.k)::integer > incoming.v::integer)",(today,p["tag"],p.get("name",""),Jsonb(levels)))
                        saved+=1
        with db() as conn:
            progression_init(conn)
            history=conn.execute("SELECT day,tag,name,levels FROM player_daily ORDER BY tag,day").fetchall()
        players={}
        for day,tag,name,levels in history:
            players.setdefault(tag,[]).append((day,name,levels))
        cutoff=today-timedelta(days=int(period)-1)
        with db() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS progression_goals (tag text PRIMARY KEY, goal integer NOT NULL CHECK(goal>=0))")
            goals=dict(conn.execute("SELECT tag,goal FROM progression_goals").fetchall())
        limits=custom_limits()
        for tag,items in players.items():
            changes=[]
            points=0
            breakdown={k:0 for k in categories}
            for i in range(1,len(items)):
                day,name,levels=items[i]
                if day<cutoff: continue
                previous=items[i-1][2]
                for key,value in levels.items():
                    if key in previous and isinstance(value,int) and isinstance(previous[key],int) and value>previous[key]:
                        gain=value-previous[key]
                        points+=gain
                        category=key.split("|")[0]
                        if category in breakdown: breakdown[category]+=gain; totals[category]+=gain
                        changes.append((day,key.split("|")[-1],previous[key],value,gain))
            daily={}
            for day,changed_unit,before,after,gain in changes:
                daily[day]=daily.get(day,0)+gain
            last_gain=None
            for i in range(1,len(items)):
                if any(k in items[i-1][2] and isinstance(v,int) and isinstance(items[i-1][2][k],int) and v>items[i-1][2][k] for k,v in items[i][2].items()): last_gain=items[i][0]
            stale=len(items)>1 and (today-(last_gain or items[0][0])).days>=14 and (today-items[-1][0]).days<=2
            latest=items[-1][2]
            caps=limits.get(latest.get("HDV"),[])
            hero_gaps=[]
            for name,cap in zip(HERO_NAMES,caps):
                level=latest.get("heroes|home|"+name)
                hero_gaps.append(dict(name=name,level=level,cap=cap,missing=max(0,cap-level) if isinstance(level,int) else None))
            if tag==selected:
                keys=sorted({k for day,name,levels in items for k,v in levels.items() if isinstance(v,int)})
                chosen=unit if unit in keys else next((k for k in keys if k.startswith("heroes|home|")),keys[0] if keys else "")
                series=[dict(day=day.isoformat(),level=levels[chosen]) for day,name,levels in items if day>=cutoff and isinstance(levels.get(chosen),int)]
                detail=dict(name=items[-1][1],keys=keys,unit=chosen,series=series,peak=max((v["level"] for v in series),default=1) or 1,hero_gaps=hero_gaps,breakdown=breakdown)
            rows.append(dict(breakdown=breakdown,tag=tag,name=items[-1][1],points=points,days=len(items),last=items[-1][0],changes=changes,daily=sorted(daily.items()),peak=max(daily.values(),default=1),stale=stale,goal=goals.get(tag,0)))
        rows.sort(key=lambda r:(-r["points"],r["name"].casefold()))
    except Exception as exc:
        from werkzeug.exceptions import HTTPException
        if isinstance(exc,HTTPException): raise
        errors.append("Base de progression temporairement indisponible.")
    return page("""<div class="hero"><div class="eyebrow">V21.3 · WARS TEAM</div><h2>Progression des joueurs</h2><p>Chaque niveau gagné = 1 point</p></div><section><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="period" value="{{period}}"><button>Enregistrer les niveaux du jour</button></form>{% if saved %}<p>{{saved}} profils enregistrés aujourd’hui.</p>{% endif %}{% for e in errors|unique %}<p class="warn">{{e}}</p>{% endfor %}<form method="get"><label>Période <select name="period">{% for n in ["7","30","90","365"] %}<option value="{{n}}" {% if period==n %}selected{% endif %}>{{n}} jours</option>{% endfor %}</select></label> <label>Joueur <select name="player"><option value="">Tous</option>{% for p in rows %}<option value="{{p.tag}}" {% if selected==p.tag %}selected{% endif %}>{{p.name}}</option>{% endfor %}</select></label><button>Afficher</button></form><p>Le premier relevé constitue la référence. Seuls les niveaux déjà observés puis améliorés sont comptés. Un relevé par jour UTC, remplacé par le dernier relevé du jour. Les bâtiments hors HDV ne sont pas fournis par Supercell.</p></section><div class="cards"><div class="stat">Points observés<h2>{{rows|sum(attribute="points")}}</h2></div><div class="stat">Joueurs suivis<h2>{{rows|length}}</h2></div></div><section><h2>Répartition des gains du clan</h2>{% for k,label in categories.items() %}<p>{{label}} · +{{totals[k]}}</p><div class="bar" style="width:{{100*totals[k]/([1,totals.values()|sum]|max)}}%"></div>{% endfor %}</section>{% if detail %}<section><h2>{{detail.name}} · Historique individuel</h2><form method="get"><input type="hidden" name="period" value="{{period}}"><input type="hidden" name="player" value="{{selected}}"><label>Unité<select name="unit">{% for k in detail["keys"] %}<option value="{{k}}" {% if k==detail.unit %}selected{% endif %}>{{categories.get(k.split("|")[0],k)}} · {{k.split("|")[-1]|jeu_fr}}{% if "|" in k %} ({{k.split("|")[1]|jeu_fr}}){% endif %}</option>{% endfor %}</select></label><button>Afficher</button></form><h3>Niveaux observés</h3>{% for v in detail.series %}<p>{{v.day}} · Niveau {{v.level}}</p><div class="bar" style="width:{{100*v.level/detail.peak}}%"></div>{% else %}<p>Aucun relevé pour cette unité sur la période.</p>{% endfor %}<h3>Héros · niveaux manquants selon HDV du dernier relevé</h3><table><tr><th>Héros</th><th>Niveau</th><th>MAX</th><th>Manquants</th></tr>{% for h in detail.hero_gaps %}<tr><td>{{h.name|jeu_fr}}</td><td>{{h.level if h.level is not none else "—"}}</td><td>{{h.cap}}</td><td>{{h.missing if h.missing is not none else "—"}}</td></tr>{% else %}<tr><td colspan="4">Limites HDV inconnues.</td></tr>{% endfor %}</table><p>Les niveaux MAX des autres unités ne sont pas enregistrés dans les anciens relevés.</p><h3>Gains individuels par catégorie</h3>{% for k,label in categories.items() %}<p>{{label}} : +{{detail.breakdown[k]}}</p>{% endfor %}</section>{% endif %}<section><h2>Classement de progression</h2>{% for p in rows %}<details><summary>{{loop.index}}. {{p.name}} · {% if p.days<2 %}Référence initiale{% else %}+{{p.points}} points{% endif %} · Dernier relevé {{p.last}} {% if p.stale %} · ⚠ Aucun gain observé depuis 14 jours{% endif %}</summary><form method="post" action="/progression-goal"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="tag" value="{{p.tag}}"><label>Objectif de points sur la période<input type="number" name="goal" min="0" max="100000" value="{{p.goal}}" required></label><button>Enregistrer</button></form>{% if p.goal %}<p>Objectif : {{p.points}} / {{p.goal}} points</p><div class="bar" style="width:{{[100,100*p.points/p.goal]|min}}%"></div>{% endif %}{% for day,gain in p.daily %}<p>{{day}} · +{{gain}}</p><div class="bar" style="width:{{100*gain/p.peak}}%"></div>{% endfor %}{% if p.changes %}<table><tr><th>Date</th><th>Unité</th><th>Avant</th><th>Après</th><th>Points</th></tr>{% for day,name,before,after,gain in p.changes %}<tr><td>{{day}}</td><td>{{name|jeu_fr}}</td><td>{{before}}</td><td>{{after}}</td><td>+{{gain}}</td></tr>{% endfor %}</table>{% else %}<p>Aucune amélioration observée sur la période.</p>{% endif %}</details>{% else %}<p>Enregistre les niveaux du jour pour commencer.</p>{% endfor %}</section><small>Les relevés automatiques sont déclenchés par la consultation du tableau de bord, au maximum toutes les 15 minutes par processus. Le bouton manuel reste disponible. Les anciens membres restent dans l’historique.</small>""",rows=rows,period=period,errors=errors,saved=saved,selected=selected,detail=detail,categories=categories,totals=totals)

def login_history_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS chef_login_history (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, identifier text NOT NULL, display_name text NOT NULL, connected_at timestamptz NOT NULL DEFAULT now())")

@app.route("/login-history",methods=["GET","POST"])
@auth
def login_history():
    if not is_primary_admin(): abort(403)
    from werkzeug.security import check_password_hash
    configured=os.environ.get("ADMIN_HISTORY_HASH","")
    error=""
    rows=[]
    unlocked=False
    if request.method=="POST":
        if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
        code=request.form.get("admin_code","")
        if configured and len(code)<=256 and check_password_hash(configured,code):
            unlocked=True
            try:
                with db() as conn:
                    login_history_init(conn)
                    rows=conn.execute("SELECT display_name, connected_at AT TIME ZONE 'America/Toronto' FROM chef_login_history ORDER BY connected_at DESC LIMIT 1000").fetchall()
            except Exception:
                error="Historique temporairement indisponible."
        else:
            time.sleep(2)
            error="Accès refusé."
    response=app.make_response(page("""<section><h2>Historique privé des connexions</h2><p>Administration · Kinim0d1</p>{% if not configured %}<p>Protection administrateur non configurée. Accès fermé.</p>{% elif not unlocked %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>Code administrateur privé<input type="password" name="admin_code" required maxlength="256" autocomplete="off"></label><button>Consulter</button></form>{% else %}<p>Dernières connexions réussies (maximum 1000) · Heure du Québec</p><table><tr><th>Profil déclaré</th><th>Date et heure</th></tr>{% for name,when in rows %}<tr><td>{{name}}</td><td>{{when.strftime("%Y-%m-%d %H:%M:%S")}}</td></tr>{% else %}<tr><td colspan="2">Aucune connexion enregistrée.</td></tr>{% endfor %}</table>{% endif %}<p class="warn">{{error}}</p><small>Les identifiants sont déclaratifs. Historique détaillé disponible uniquement depuis l'installation de cette fonction.</small></section>""",configured=bool(configured),unlocked=unlocked,rows=rows,error=error))
    response.headers["Cache-Control"]="no-store"
    return response

HERO_NAMES=["Barbarian King","Archer Queen","Minion Prince","Grand Warden","Royal Champion","Dragon Duke"]
HERO_LABELS=["Roi","Reine","Prince","Gardien","Championne","Duc"]
# Home village hero caps, in HERO_NAMES order. Zero means unavailable at this TH.
HERO_LIMITS={
    4:[1,0,0,0,0,0], 5:[1,0,0,0,0,0], 6:[1,0,0,0,0,0],
    7:[10,0,0,0,0,0], 8:[20,10,0,0,0,0], 9:[30,30,10,0,0,0],
    10:[40,40,20,0,0,0], 11:[50,50,30,20,0,0], 12:[65,65,40,40,0,0],
    13:[75,75,50,50,25,0], 14:[85,85,60,60,30,0],
    15:[90,90,70,65,40,10],16:[95,95,80,70,45,15],17:[100,100,90,75,50,20],18:[110,110,95,85,55,25],19:[115,115,100,90,60,30]}
def comments_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS player_comments (tag text PRIMARY KEY, comment text NOT NULL)")
@app.post("/player-comment")
@auth
def player_comment():
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    tag=request.form.get("tag","")
    clan,e=api(clanpath())
    if e or tag not in {m["tag"] for m in clan.get("memberList",[])}: abort(400)
    with db() as conn:
        comments_init(conn)
        conn.execute("INSERT INTO player_comments VALUES (%s,%s) ON CONFLICT(tag) DO UPDATE SET comment=EXCLUDED.comment",(tag,request.form.get("comment","")[:500]))
        audit_change(conn,"commentaire",tag)
        roster_init(conn)
        conn.execute("INSERT INTO member_note_history(tag,author,note) VALUES (%s,%s,%s)",(tag,session.get("username",""),request.form.get("comment","")[:500]))
    return redirect("/comments")
def home_league_order(name):
    text = name.casefold().strip()
    if "legend" in text or "légende" in text:
        division = text.rsplit(" ", 1)[-1]
        return {"iii": 34, "ii": 35, "i": 36}.get(division, 34)
    number = re.search(r"\b(\d+)\s*$", text)
    if number:
        return int(number.group(1))
    legacy = re.fullmatch(r"(bronze|silver|gold|crystal|master|champion|titan)(?: league)? (i{1,3})", text)
    if legacy:
        families = ("bronze","silver","gold","crystal","master","champion","titan")
        return 3 * families.index(legacy[1]) + 4 - len(legacy[2])
    return None

def recent_hero_gains(tags):
    from datetime import timedelta
    today=datetime.now(timezone.utc).date()
    samples={}
    if tags:
        try:
            with db() as conn:
                for day, tag, levels in conn.execute("SELECT day,tag,levels FROM player_daily WHERE tag=ANY(%s) AND day BETWEEN %s AND %s ORDER BY day",(tags,today-timedelta(days=29),today)):
                    samples.setdefault(tag,[]).append((day,levels))
        except Exception:
            app.logger.warning("Recent hero observations unavailable")
    result={}
    for tag, records in samples.items():
        result[tag]={}
        for days in (7,30):
            period=[levels for day,levels in records if (today-day).days<days]
            if len(period)<2: continue
            changes={}
            for hero,label in zip(HERO_NAMES,HERO_LABELS):
                key="heroes|home|"+hero
                values=[row[key] for row in period if isinstance(row.get(key),int)]
                if len(values)>=2:
                    changes[label]=sum(max(0,b-a) for a,b in zip(values,values[1:]))
            if changes: result[tag][days]=dict(total=sum(changes.values()),changes=changes)
    return result

@app.route("/")
@auth
def index():
    clan,e=api(clanpath())
    members=clan.get("memberList",[])
    errors=[e] if e else []
    def fetch(m):
        return api("/players/"+quote(m["tag"],safe=""))
    with ThreadPoolExecutor(max_workers=8) as pool:
        profiles=list(pool.map(fetch,members))
    queue_progress(profiles)
    if not e and clan.get("tag")==TAG and isinstance(clan.get("memberList"),list): queue_roster(members)
    rows=[]
    hero_limits=custom_limits()
    for m,(p,err) in zip(members,profiles):
        if err: errors.append(err)
        th=m.get("townHallLevel",0)
        levels={x["name"]:x["level"] for x in p.get("heroes",[]) if x.get("village")=="home"}
        values=[levels.get(n,0) for n in HERO_NAMES] if not err else [None]*6
        limits=hero_limits.get(th)
        total=sum(values) if not err else None
        missing=sum(max(0,b-a) for a,b in zip(values,limits)) if limits and total is not None else None
        percent=100*(sum(limits)-missing)/sum(limits) if missing is not None else None
        league=p.get("leagueTier") or p.get("league") or m.get("leagueTier") or m.get("league") or {}
        league_name=league.get("name") or "—" if isinstance(league,dict) else str(league)
        rows.append(dict(m=m,league_order=home_league_order(league_name),values=values,limits=limits,total=total,missing=missing,percent=percent,league=game_fr(league_name)))
    rows.sort(key=lambda r:-(r["percent"] if r["percent"] is not None else -1))
    gains=recent_hero_gains([r["m"]["tag"] for r in rows])
    for row in rows: row["gains"]=gains.get(row["m"]["tag"],{})
    known=[r for r in rows if r["percent"] is not None]
    distribution=sorted(Counter(m.get("townHallLevel",0) for m in members).items(),reverse=True)
    stats=[("Membres",str(len(rows))+"/50"),("Développement moyen",f'{sum(r["percent"] for r in known)/len(known):.1f} %' if known else "—"),("Héros MAX",sum(sum(v>=l and l>0 for v,l in zip(r["values"],r["limits"])) for r in known)),("Niveaux manquants",sum(r["missing"] for r in known) if known else "—"),("Joueurs héros MAX",sum(r["percent"]==100 for r in known)),("Victoires GDC",clan.get("warWins","—"))]
    # V28: use official war data, never illustrative scores.
    current_war,war_error=api(clanpath("/currentwar"))
    history,history_error=api(clanpath("/warlog?limit=10"))
    recent=[w for w in history.get("items",[]) if isinstance(w.get("clan",{}).get("attacks"),int) and isinstance(w.get("teamSize"),int) and w["teamSize"]>0 and isinstance(w.get("attacksPerMember"),int) and w["attacksPerMember"]>0] if not history_error else []
    expected=sum(w["teamSize"]*w["attacksPerMember"] for w in recent)
    participation=100*sum(w["clan"]["attacks"] for w in recent)/expected if expected else None
    results=[w for w in history.get("items",[])[:10] if w.get("result") in ("win","lose","tie")] if not history_error else []
    wins=sum(w["result"]=="win" for w in results)
    win_rate=f"{100*wins/len(results):.1f} %".replace(".",",") if results else "—"
    missed=sum(max(0,w["teamSize"]*w["attacksPerMember"]-w["clan"]["attacks"]) for w in recent)
    home_kpis=[
        ("Membres",f"{len(rows)}/50" if not e else "—",f"{max(0,50-len(rows))} places disponibles" if not e else "Effectif indisponible"),
        ("Taux de victoire",win_rate,f"{wins}/{len(results)} guerres gagnées" if results else "Historique indisponible"),
        ("Joueurs héros MAX",f"{stats[4][1]}/{len(known)}" if known else "—",f"{len(known)}/{len(rows)} profils évalués" if known else "Barème indisponible"),
        ("Participation",f"{participation:.1f} %".replace(".",",") if participation is not None else "—",f"{missed} attaques manquées · {len(recent)} guerres" if recent else "Historique insuffisant"),
    ]
    war_capacity=(current_war.get("teamSize") or 0)*(current_war.get("attacksPerMember") or 2)
    war_deadline=""
    try:
        war_phase = {"preparation": "startTime", "inWar": "endTime"}.get(current_war.get("state"))
        raw = current_war.get(war_phase, "")
        war_deadline=datetime.strptime(raw,"%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc).isoformat()
    except (ValueError,TypeError): pass
    paths=[clanpath()]+["/players/"+quote(m["tag"],safe="") for m in members]
    stamps=[cache.get(p,(0,None))[0] for p in paths]
    age=max(0,time.monotonic()-min(stamps)) if stamps and all(stamps) else None
    updated=datetime.fromtimestamp(time.time()-age,timezone.utc).isoformat() if age is not None else ""
    remaining=max(0,int(min(api_ttl(p)-(time.monotonic()-s) for p,s in zip(paths,stamps)))) if age is not None else 0
    try:
        with db() as conn:
            chief_tables(conn)
            handover=conn.execute("SELECT event,author,to_char(sent_at AT TIME ZONE 'America/Toronto','DD/MM HH24:MI') FROM chief_reminders ORDER BY sent_at DESC LIMIT 3").fetchall()
    except Exception: handover=None
    active_key=planner_key(current_war) if not war_error and current_war.get("state")=="inWar" else None
    last_ping=reminder_state("GDC "+current_war["endTime"]+" "+current_war["opponent"]["tag"]) if active_key else None
    war_members=current_war.get("clan",{}).get("members")
    pending_count=sum(len(m.get("attacks",[]))<(current_war.get("attacksPerMember") or 2) for m in war_members) if war_members else None
    return page("""<style>.hero-scroll{max-height:none!important;overflow:visible!important;padding:0}.hero-table{width:100%}.hero-table th button{white-space:normal}.hero-table td{white-space:normal!important}@media(max-width:1100px){.hero-scroll{overflow-x:auto!important}.hero-table{min-width:850px}}.hero-table th{position:sticky;top:0;z-index:2;background:#3a475b;cursor:pointer;white-space:nowrap}.hero-table td{white-space:nowrap}.hero-table .maxhero{background:#263f59;color:#a8cdf2;font-weight:bold}.hero-table input{min-width:150px;margin:0;padding:6px}.hero-table button{padding:6px}.hero-table th button{background:none;border:0;color:#ffe8b7}.hero-table .hero-symbol{display:block;font-size:24px}</style><div class="hero" id="v28-clan-hero"><div class="eyebrow">QUARTIER GÉNÉRAL</div><h2>{{custom_title}}</h2><p>Clan niveau {{clan.get("clanLevel","—")}} · {{clan.get("tag","—")}}</p><span class="{{ 'v28-fresh' if updated and not errors and remaining>0 else 'v28-stale' }}">● {{ "Données actualisées" if updated and not errors and remaining>0 else "Données à vérifier" }}</span>{% if clan.get("badgeUrls",{}).get("medium") %}<img class="clan-crest" src="{{clan.badgeUrls.medium}}" alt="Blason officiel du clan">{% else %}<svg class="clan-crest" viewBox="0 0 64 76" role="img" aria-label="Emblème Wars Team"><path d="M32 3 59 11 55 43Q51 61 32 72 13 61 9 43L5 11Z" fill="#293141" stroke="#f5c96d" stroke-width="2.5"/><path d="M32 9 53 15 49 42Q46 57 32 65 18 57 15 42L11 15Z" fill="none" stroke="#a18049"/><path d="m23 20 5 2h8l5-2-3 8H26zM16 32h7l5 17 4-12 4 12 5-17h7l-9 25h-6l-1-5-1 5h-6z" fill="#ffe8b7"/></svg>{% endif %}</div>{% for e in errors|unique %}<p class="warn">{{e}}</p>{% endfor %}<div id="v8data"><section class="v28-war"><div class="v28-war-heading"><h3>{{ {"inWar":"Guerre en cours","preparation":"Préparation de guerre","warEnded":"Dernière guerre"}.get(current_war.get("state"),"Guerre de clan") }}</h3>{% if war_deadline %}{% if current_war.state=="preparation" %}Début · {% endif %}<time data-phase="{{current_war.state}}" datetime="{{war_deadline}}">{{war_deadline[:16]|replace("T"," ")}} UTC</time>{% endif %}</div>{% if not war_error and current_war.get("clan") and current_war.get("opponent") and current_war.get("state") in ["inWar","preparation","warEnded"] %}{% set a=current_war.clan %}{% set b=current_war.opponent %}<div class="v28-duel">{% for side in [a,b] %}<div class="{{'v28-enemy' if loop.last else 'v28-own'}}">{% if side.get("badgeUrls",{}).get("small") %}<img src="{{side.badgeUrls.small}}" alt="" width="38" height="38">{% else %}<svg class="v28-war-shield" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2l8 4v6c0 4-3 8-8 10-5-2-8-6-8-10V6z"/></svg>{% endif %}<b>{{side.get("name","—")}}</b><strong>{{side.get("stars","—")}} ★</strong></div>{% if loop.first %}<span>contre</span>{% endif %}{% endfor %}</div>{% set total=a.get("stars",0)+b.get("stars",0) %}<div class="v28-war-bar" aria-hidden="true"><i style="width:{{100*a.get('stars',0)/total if total else 50}}%"></i></div><div class="v28-war-heading"><small>{{a.get("attacks","—")}}/{{war_capacity}} attaques</small><small>{{b.get("attacks","—")}}/{{war_capacity}} attaques</small></div>{% if current_war.state=="inWar" and war_capacity and a.get("attacks") is number %}<p><a href="/war?filtre=restantes#attaques">{% set left=[0,war_capacity-a.attacks]|max %}{{left}} {{ 'attaque restante' if left==1 else 'attaques restantes' }} · Voir les joueurs{% if pending_count is not none %} ({{pending_count}}){% endif %}</a>{% if last_ping and last_ping.row %}<br><small>Dernière relance : {{last_ping.row[0]}} · {{last_ping.row[1]}} (Toronto)</small>{% endif %}</p>{% endif %}<a href="/war">Voir la guerre</a>{% elif last_result %}<p>Dernier résultat · <strong>{{ {"win":"Victoire","lose":"Défaite","tie":"Égalité"}[last_result.result] }}</strong> contre {{last_result.get("opponent",{}).get("name","adversaire inconnu")}} · {{last_result.get("clan",{}).get("stars","—")}} à {{last_result.get("opponent",{}).get("stars","—")}} ★</p><a href="/warlog">Historique des guerres</a>{% else %}<p>{{war_error or "Aucune guerre en cours. Aucun résultat récent disponible."}}</p>{% endif %}</section><p class="warn" style="font-size:13px">{% if not updated or errors %}Fraîcheur : données incomplètes ou indisponibles.{% else %}Relevé le plus ancien : <time datetime="{{updated}}">{{updated[:16]|replace("T"," ")}} UTC</time>{% if remaining==0 %} · Actualisation nécessaire{% endif %}{% endif %}</p>{% if handover %}<details><summary>Dernières relances des chefs</summary>{% for event,author,stamp in handover %}<p>{{event.split()[0]}} du {{event.split()[1][6:8]}}/{{event.split()[1][4:6]}} · {{author}} · {{stamp}} (Toronto)</p>{% endfor %}</details>{% endif %}<div class="v8cards v28-primary">{% for label,value,detail in home_kpis %}{% set symbol=home_icons[loop.index0] %}<article><small><svg class="v28-stat-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="{{symbol}}"/></svg> {{label}}</small><strong>{{value}}</strong><small>{{detail}}</small></article>{% endfor %}</div><h3 style="color:#f5c96d;margin:12px 0 0">Accès rapides</h3><div class="v28-shortcuts" aria-label="Accès rapides"><a href="/donations"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 9h18v4H3zM5 13v8h14v-8M12 9v12M12 9C3 9 5 1 12 9M12 9c9 0 7-8 0 0"/></svg>Dons</a><a href="/capital"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 21V8h4V3h4v5h2V3h4v5h4v13zM10 21v-6h4v6"/></svg>Capitale</a><a href="/rankings"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 3h8l-2 7h-4zM12 10a5 5 0 1 0 0 10 5 5 0 0 0 0-10"/></svg>Classement</a></div>{{premium_tools()}}<details class="v28-extra"><summary>Statistiques détaillées des héros</summary><div class="v8cards">{% for label,value in stats[1:6] %}<article><small>{{label}}</small><strong>{{value}}</strong></article>{% endfor %}</div></details><section class="v8composition"><h3>Composition du clan</h3>{% for hdv,count in distribution %}<div class="v8dist"><b>HDV {{hdv}}</b><div><i style="width:{{100*count/(distribution|map(attribute=1)|max)}}%"></i></div><span>{{count}} joueurs</span></div>{% endfor %}<small>Développement : {{known_count}} profils avec barème disponible.</small></section><div id="v8status" data-updated="{{updated}}" data-remaining="{{remaining}}"></div></div><section class="roster-controls"><div class="roster-line"><h2>Effectif et héros</h2><form id="v8refresh" method="post" action="/refresh"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>Actualiser</button></form></div><input type="search" id="heroSearch" aria-label="Rechercher un joueur" placeholder="Rechercher un joueur"><div class="roster-line"><label>Affichage <select id="v29-view"><option value="full">Tableau complet</option><option value="brief">Résumé</option></select></label><label>Progression observée <select id="v29-period"><option value="0">Masquée</option><option value="7">7 jours</option><option value="30">30 jours</option></select></label><button type="button" id="v29-sort" hidden>Trier par gains ↓</button></div><details class="roster-filters"><summary>Filtres du tableau</summary><div class="v8filters"><select id="v8role" aria-label="Rôle"><option value="">Tous les rôles</option><option value="leader">Chef</option><option value="coLeader">Chef adjoint</option><option value="admin">Aîné</option><option value="member">Membre</option></select><select id="v8league" aria-label="Filtrer par ligue"><option value="">Toutes les ligues</option></select><select id="v8dev" aria-label="Développement des héros"><option value="">Tous les niveaux</option><option value="max">Héros MAX</option><option value="near">À 5 niveaux ou moins du maximum</option><option value="missing">À améliorer</option><option value="unknown">Inconnu</option></select></div><div id="v8hdv"><button type="button" data-hdv="">Tous</button>{% for hdv,count in distribution %}<button type="button" data-hdv="{{hdv}}">HDV {{hdv}}</button>{% endfor %}</div></details><div class="roster-line"><div id="war-pick" data-owner="{{session.username}}"><button type="button" id="pick-toggle" aria-expanded="false">Préparer une guerre</button><div id="pick-tools" hidden><span id="pick-count" role="status"></span> · <a id="pick-review" href="/war-planner?selection=1#composition">Vérifier dans le planificateur</a> <button type="button" id="pick-clear">Vider ma sélection</button></div></div></div><div class="roster-count"><small id="v8count" role="status"></small> <button id="v8reset" type="button" hidden>Réinitialiser les filtres</button></div></section><section class="hero-scroll hero-roster" aria-label="Tableau des héros" tabindex="0"><table class="hero-table" id="heroTable" aria-label="Niveaux et progression des héros du clan"><thead><tr>{% for label in ["Joueur","Rang","Ligue","HDV"]+labels+["Total","Max total","Manque","MAX %"] %}<th><button type="button" data-col="{{loop.index0}}">{% if 4<=loop.index0<10 %}{% if hero_icons is defined %}<img class="roster-portrait" width="32" height="32" alt="" src="https://raw.githubusercontent.com/ClashKingInc/ClashKingAssets/996a639ec887560bead815f76bc3942d1c931930/assets/{{hero_icons[loop.index0-4]}}" referrerpolicy="no-referrer" onerror="this.hidden=true">{% endif %}{% endif %}{{label}} <span class="sort-arrow" aria-hidden="true">↕</span></button></th>{% endfor %}</tr></thead><tbody>{% for r in rows %}<tr data-hdv="{{r.m.townHallLevel}}" data-role="{{r.m.role}}" data-percent="{{r.percent if r.percent is not none else -1}}" data-missing="{{r.missing if r.missing is not none else -1}}">{% set gains=r.gains|default({}) %}<td data-sort="{{r.m.name}}"><input hidden class="pick-player" type="checkbox" value="{{r.m.tag}}" aria-label="Sélectionner {{r.m.name}}">{% if r.percent==100 %}<span title="Tous les héros MAX" style="color:#ffe8b7">♛ </span>{% endif %}<a href="{{url_for('player',tag=r.m.tag.lstrip('#'))}}">{{r.m.name}}</a><details class="v29-detail"><summary>Héros</summary><div>{% for value in r['values'] %}{% set cap=r.limits[loop.index0] if r.limits else none %}<p>{{labels[loop.index0]}} · {{value if value is not none and cap!=0 else '—'}}{% if cap %} / {{cap}}{% endif %}</p>{% endfor %}</div></details>{% for days in [7,30] %}{% set g=gains.get(days) %}<details class="v29-gain" data-period="{{days}}" data-gain="{{g.total if g else '—'}}"><summary>{{'+' ~ g.total if g else 'Relevés insuffisants'}}</summary>{% if g %}{% for label,n in g.changes.items() if n %}<p>{{label}} +{{n}}</p>{% else %}<p>Aucun gain observé.</p>{% endfor %}{% endif %}</details>{% endfor %}</td><td>{{{"leader":"Chef","coLeader":"Chef adjoint","admin":"Aîné","member":"Membre"}.get(r.m.role,r.m.role)}}</td><td data-sort="{{r.league_order if r.league_order is number else '—'}}">{{r.league}}</td><td>{{r.m.townHallLevel}}</td>{% for v in r['values'] %}{% set cap=r.limits[loop.index0] if r.limits else none %}<td data-sort="{{v if v is not none and cap!=0 else '—'}}" class="{{'maxhero' if r.limits and v is not none and r.limits[loop.index0]>0 and v>=r.limits[loop.index0] else ''}}"><span class="hero-level">{{v if v is not none and cap!=0 else '—'}}{% if cap %}<small> / {{cap}}</small>{% endif %}</span></td>{% endfor %}{% for v in [r.total,r.limits|sum if r.limits else none,r.missing,r.percent] %}<td data-sort="{{v if v is not none else '—'}}">{{('%.1f'|format(v)~' %') if loop.last and v is not none else (v if v is not none else '—')}}{% if loop.last and v is not none %}<div class="v8meter"><i style="width:{{v}}%;background:{{'#a8cdf2' if v>=95 else '#cfac69' if v>=85 else '#d18b65'}}"></i></div>{% endif %}</td>{% endfor %}</tr>{% endfor %}</tbody></table></section><p class="roster-legend">Vert : niveau maximum selon le HDV. <a href="/progression">Enregistrer un relevé</a> · <a href="/donations">Voir les dons</a></p><small>Niveaux maximums par HDV, du niveau 4 au niveau 19. </small><button type="button" id="v8top" title="Retour en haut">↑</button><style>.v8cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin:18px 0}.v8cards article{background:#3a475b;border:1px solid #394457;border-radius:12px;padding:15px}.v8cards strong{display:block;font-size:25px;color:#ffe8b7}.v8dist{display:grid;grid-template-columns:70px 1fr 85px;gap:10px;align-items:center;margin:8px 0}.v8dist>div,.v8meter{background:#3c3a36;border-radius:8px;height:8px;overflow:hidden}.v8dist i,.v8meter i{display:block;height:100%;background:#cfac69}.v8filters,#v8hdv{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0}.hero-table tbody tr{background:var(--rowbg)!important}.hero-table td:first-child{position:sticky;left:0;background:var(--rowbg);z-index:1}.hero-table th:first-child{left:0;z-index:3}.hero-table td.maxhero{background:#263f59!important}.v8meter{margin-top:5px;min-width:65px}#v8top{position:fixed;bottom:20px;right:20px;z-index:5}#v8status{color:#cfc7b8;font-size:13px}#heroTable .v29-detail,#heroTable .v29-gain{display:none}#heroTable[data-view=brief]{min-width:0;width:100%}#heroTable[data-view=brief] tr>:not(:first-child):not(:nth-child(4)):not(:last-child){display:none}#heroTable[data-view=brief] .v29-detail,#heroTable[data-period="7"] [data-period="7"],#heroTable[data-period="30"] [data-period="30"]{display:block;font-size:.8rem}#heroTable details summary{cursor:pointer;color:#f1cd88}#heroTable details p{margin:4px 0}
.roster-controls .roster-line,.roster-controls .roster-count{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}.roster-controls h2,.roster-controls form{margin:0}.roster-controls #heroSearch{width:100%;max-width:none;margin:12px 0 0}.roster-filters{border-block:1px solid #3f3c38;padding:8px 0}.roster-filters summary{cursor:pointer;color:#f5c96d;padding:5px 0}.roster-filters select{flex:1 1 145px;min-width:0}.roster-count{margin-top:12px;color:#d5ccbd}.roster-legend{font-size:.85rem}.roster-controls+.hero-roster{margin-top:8px}#v8hdv button.active{background:#f5c96d;color:#252b38}
body.dashboard main section.hero-roster{padding:0;overflow:auto!important;max-height:min(72vh,760px)!important;border:1px solid #47433f;border-top:2px solid #927544;border-radius:14px;background:#3a475b;scrollbar-color:#54617a #252423}
.roster-portrait{display:block;object-fit:contain;margin:0 auto 4px}
#heroTable tr>:is(:nth-child(5),:nth-child(11)){border-inline-start:1px solid #54617a}
#heroTable{border-collapse:separate;border-spacing:0;min-width:880px;font-variant-numeric:tabular-nums}
#heroTable th,#heroTable td{text-align:center;border:0;border-bottom:1px solid #3b3835}
#heroTable th{background:#2a2927!important;vertical-align:bottom}
#heroTable th button{font-size:.75rem;line-height:1.2;padding:9px 5px;text-transform:none;letter-spacing:0}
#heroTable th[aria-sort=ascending],#heroTable th[aria-sort=descending]{box-shadow:inset 0 -2px #f1cd88}
#heroTable .sort-arrow{color:#a49b8e}#heroTable th:not([aria-sort=none]) .sort-arrow{color:#ffe8b7}
#heroTable tbody tr{--rowbg:#252b38}#heroTable tbody tr:nth-child(even){--rowbg:#282625}
#heroTable tbody tr:is(:hover,:focus-within){--rowbg:#31302d}
#heroTable td{background:var(--rowbg);padding:10px 8px}

#heroTable td:first-child,#heroTable th:first-child{text-align:left;min-width:105px;max-width:165px;padding-left:14px;border-right:1px solid #46433e}
#heroTable td:first-child a{color:#ffe8b7;overflow-wrap:anywhere}
#heroTable td:nth-child(2),#heroTable td:nth-child(3){color:#d3cabb;font-size:.84rem}
#heroTable .hero-symbol{background:#3a475b;border:1px solid #394457;border-radius:8px;width:28px;height:28px;line-height:26px;font-size:16px;margin:0 auto 5px}
#heroTable input.pick-player{width:18px;min-width:18px;height:18px;vertical-align:middle;margin:0 6px 0 0}#heroTable .hero-level{display:inline-block;min-width:2.1em;border-radius:6px;padding:2px 4px;color:#ede6d8;background:#3a475b}
#heroTable td.maxhero{background:var(--rowbg)!important;box-shadow:none}
#heroTable td.maxhero .hero-level{color:#a8cdf2;background:#394457;box-shadow:inset 0 0 0 1px #54617a}
#heroTable td:last-child{text-align:right;color:#ffe8b7}
#heroTable .v8meter{height:4px;min-width:50px;background:#403d39}
@media(max-width:760px){ #heroTable{font-size:.85rem}#heroTable td:first-child,#heroTable th:first-child{min-width:94px;max-width:116px;padding-left:8px}#heroTable td{padding:8px 5px}}
</style><script>(()=>{const $=id=>document.getElementById(id);let col=13,dir=-1,hdv='',busy=false,deadline=Date.now()+900000;const view=$('v29-view'),period=$('v29-period'),gainSort=$('v29-sort'),table=$('heroTable');
function layout(){table.dataset.view=view.value;table.dataset.period=period.value;gainSort.hidden=period.value==='0';if(gainSort.hidden&&col===14){col=13;dir=-1}gainSort.textContent='Trier par gains '+(col===14&&dir===1?'↑':'↓')}
view.value='full';
view.onchange=()=>{layout();apply()};period.onchange=()=>{if(period.value!=='0'){col=14;dir=-1}layout();apply()};
gainSort.onclick=()=>{dir=col===14?-dir:-1;col=14;layout();apply()};
function syncLeagues(){
 const select=$('v8league'),selected=select.value,leagues=new Map();
 for(const row of $('heroTable').tBodies[0].rows){
   const cell=row.cells[2];leagues.set(cell.textContent.trim(),Number(cell.dataset.sort)||0);
 }
 const options=[new Option('Toutes les ligues','')];
 for(const [name] of [...leagues].sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0],'fr'))){
   options.push(new Option(name==='—'?'Ligue inconnue':name,name));
 }
 select.replaceChildren(...options);select.value=leagues.has(selected)?selected:'';
}
function apply(){const t=$('heroTable'),b=t.tBodies[0],rows=Array.from(b.rows),q=$('heroSearch').value.toLowerCase(),role=$('v8role').value,dev=$('v8dev').value;const ranks={leader:1,coLeader:2,admin:3,member:4};const val=r=>col===14?r.querySelector('[data-period="'+$('v29-period').value+'"]').dataset.gain:col===1?(ranks[r.dataset.role]??'—'):r.cells[col].dataset.sort??r.cells[col].textContent.trim();rows.sort((a,z)=>{let x=val(a),y=val(z);if(x==='—')return y==='—'?0:1;if(y==='—')return -1;return dir*(col>=1&&Number.isFinite(Number(x))&&Number.isFinite(Number(y))?Number(x)-Number(y):x.localeCompare(y,'fr',{numeric:true,sensitivity:'base'}))});let n=0;const frag=document.createDocumentFragment();for(const r of rows){const p=Number(r.dataset.percent);r.hidden=!(r.cells[0].dataset.sort.toLowerCase().includes(q)&&(!$('v8league').value||r.cells[2].textContent.trim()===$('v8league').value)&&(!hdv||r.dataset.hdv===hdv)&&(!role||r.dataset.role===role)&&(!dev||(dev==='max'&&p===100)||(dev==='near'&&Number(r.dataset.missing)>0&&Number(r.dataset.missing)<=5)||(dev==='missing'&&p>=0&&p<100)||(dev==='unknown'&&p<0)));if(!r.hidden)n++;frag.appendChild(r)}b.appendChild(frag);for(const cell of t.tHead.rows[0].cells){const active=cell.cellIndex===col;cell.setAttribute('aria-sort',active?(dir>0?'ascending':'descending'):'none');cell.querySelector('.sort-arrow').textContent=active?(dir>0?'↑':'↓'):'↕'}const filtered=Boolean(q||role||dev||hdv||$('v8league').value);
$('v8reset').hidden=!filtered;
$('v8count').textContent=n||!rows.length?n+' / '+rows.length+' joueurs':'Aucun joueur ne correspond aux filtres.';
$('v8hdv').querySelectorAll('button').forEach(x=>x.classList.toggle('active',x.dataset.hdv===hdv))}function sync(){const s=$('v8status');deadline=Date.now()+Math.max(0,Number(s.dataset.remaining))*1000;tick()}function tick(){const warTime=document.querySelector('.v28-war time[datetime]');if(warTime&&warTime.dateTime){const end=Date.parse(warTime.dateTime);if(Number.isFinite(end)){const mins=Math.max(0,Math.ceil((end-Date.now())/60000));warTime.textContent=warTime.dataset.phase==='preparation'?new Date(end).toLocaleString('fr-CA'):Math.floor(mins/60)+' h '+String(mins%60).padStart(2,'0')+' min';warTime.title=new Date(end).toLocaleString('fr-CA')}}const s=$('v8status'),left=Math.max(0,Math.ceil((deadline-Date.now())/1000));s.textContent='Dernier relevé complet : '+(s.dataset.updated?new Date(s.dataset.updated).toLocaleString('fr-CA'):'indisponible')+' · '+(busy?'Actualisation en cours…':'Prochaine vérification : '+Math.floor(left/60)+' min '+left%60+' s')}async function refresh(manual=false){if(busy)return;busy=true;tick();try{if(manual){const r=await fetch('/refresh',{method:'POST',body:new FormData($('v8refresh')),redirect:'follow'});if(!r.ok)throw Error()}const r=await fetch('/',{cache:'no-store'});if(!r.ok)throw Error();const d=new DOMParser().parseFromString(await r.text(),'text/html');if(!d.getElementById('heroTable'))throw Error();$('heroTable').tBodies[0].replaceWith(d.getElementById('heroTable').tBodies[0]);$('v8data').replaceWith(d.getElementById('v8data'));const hero=d.getElementById('v28-clan-hero');if(hero)$('v28-clan-hero').replaceWith(hero);syncLeagues();apply();document.dispatchEvent(new Event("war-roster-updated"));sync();deadline=Math.max(deadline,Date.now()+15000)}catch(e){deadline=Date.now()+30000;$('v8status').dataset.updated=$('v8status').dataset.updated||''}finally{busy=false;tick()}}$('heroTable').querySelectorAll('[data-col]').forEach(el=>el.onclick=()=>{let n=Number(el.dataset.col);dir=n===col?-dir:(n===2?-1:1);col=n;apply()});$('heroSearch').oninput=apply;$('v8reset').onclick=()=>{
 hdv='';
 for(const id of ['heroSearch','v8role','v8dev','v8league']){
   const field=$(id);
   if(field.value){field.value='';field.dispatchEvent(new Event(id==='heroSearch'?'input':'change',{bubbles:true}))}
 }
 apply();$('heroSearch').focus();
};
syncLeagues();$('v8league').onchange=apply;$('v8role').onchange=apply;$('v8dev').onchange=apply;$('v8hdv').onclick=e=>{if(e.target.matches('[data-hdv]')){hdv=e.target.dataset.hdv;apply()}};$('v8top').onclick=()=>window.scrollTo({top:0,behavior:'smooth'});$('v8refresh').onsubmit=e=>{e.preventDefault();refresh(true)};layout();apply();sync();const fields=['heroSearch','v8role','v8league','v8dev','v29-view','v29-period'];
const panel=table.closest('.hero-roster');
addEventListener('pagehide',()=>{history.replaceState({...history.state,warTable:{fields:fields.map(id=>$(id).value),col,dir,hdv,top:panel.scrollTop,left:panel.scrollLeft,y:scrollY,filters:document.querySelector('.roster-filters').open}},'')});
function restore(){const st=history.state?.warTable;if(!st)return;fields.forEach((id,i)=>{$(id).value=st.fields[i]});col=st.col;dir=st.dir;hdv=st.hdv;document.querySelector('.roster-filters').open=st.filters;layout();apply();requestAnimationFrame(()=>{panel.scrollTop=st.top;panel.scrollLeft=st.left;window.scrollTo(0,st.y)})}
addEventListener('pageshow',restore);
setInterval(()=>{tick();if(!document.hidden&&Date.now()>=deadline)refresh()},1000)})()</script>""",clan=clan,rows=rows,errors=errors,labels=HERO_LABELS,hero_icons=[UNIT_ICONS[n] for n in HERO_NAMES],stats=stats,home_kpis=home_kpis,home_icons=["M2 21v-3a5 5 0 0 1 10 0v3M7 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6m8 2a5 5 0 0 1 5 5v3m-5-16a3 3 0 0 1 0 6","M7 3h10v7a5 5 0 0 1-10 0zm0 2H3v4a4 4 0 0 0 4 4m10-8h4v4a4 4 0 0 1-4 4m-5 2v6m-5 0h10","M3 18l6-6 4 4 8-9m-6 0h6v6","M12 2l8 4v6c0 4-3 8-8 10-5-2-8-6-8-10V6zm-4 10 3 3 5-6"],last_result=next((w for w in history.get("items",[]) if w.get("result") in ("win","lose","tie")),None) if not history_error and not war_error and current_war.get("state")=="notInWar" else None,current_war=current_war,war_error=war_error,war_capacity=war_capacity,war_deadline=war_deadline,home_tools=True,last_ping=last_ping,pending_count=pending_count,handover=handover,participation=participation,recent_count=len(recent),distribution=distribution,known_count=len(known),updated=updated,remaining=remaining,custom_title=settings_read().get("title",clan.get("name","Wars Team")))

def ultimate_notes_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS chief_notes (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, tag text NOT NULL, body text NOT NULL, category text NOT NULL, priority text NOT NULL, author text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), pinned boolean NOT NULL DEFAULT false, archived boolean NOT NULL DEFAULT false, revision integer NOT NULL DEFAULT 1)")
    conn.execute("CREATE TABLE IF NOT EXISTS chief_note_versions (note_id bigint NOT NULL REFERENCES chief_notes(id), revision integer NOT NULL, snapshot jsonb NOT NULL, actor text NOT NULL, changed_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(note_id,revision))")

@app.post("/comments/ultimate")
@auth
def ultimate_note_change():
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    from psycopg.types.json import Jsonb
    action=request.form.get("action","")
    actor=session["username"]
    body=request.form.get("body","").strip()
    category=request.form.get("category","").strip()
    priority=request.form.get("priority","normal")
    if action in ("create","edit") and (not body or len(body)>2000 or not category or len(category)>60 or priority not in ("low","normal","high","urgent")): abort(400)
    with db() as conn:
        ultimate_notes_init(conn)
        if action=="create":
            tag=request.form.get("tag","")
            clan,e=api(clanpath())
            if e or tag not in {m["tag"] for m in clan.get("memberList",[])}: abort(400)
            note_id=conn.execute("INSERT INTO chief_notes(tag,body,category,priority,author) VALUES (%s,%s,%s,%s,%s) RETURNING id",(tag,body,category,priority,actor)).fetchone()[0]
        elif action in ("edit","pin","unpin","archive","restore"):
            note_id=request.form.get("id",type=int)
            revision=request.form.get("revision",type=int)
            old=conn.execute("SELECT to_jsonb(n),revision FROM chief_notes n WHERE id=%s FOR UPDATE",(note_id,)).fetchone()
            if not old: abort(404)
            if old[1]!=revision: abort(409)
            conn.execute("INSERT INTO chief_note_versions(note_id,revision,snapshot,actor) VALUES (%s,%s,%s,%s)",(note_id,revision,Jsonb(old[0]),actor))
            if action=="edit":
                conn.execute("UPDATE chief_notes SET body=%s,category=%s,priority=%s,revision=revision+1,updated_at=now() WHERE id=%s",(body,category,priority,note_id))
            elif action in ("pin","unpin"):
                conn.execute("UPDATE chief_notes SET pinned=%s,revision=revision+1,updated_at=now() WHERE id=%s",(action=="pin",note_id))
            else:
                conn.execute("UPDATE chief_notes SET archived=%s,revision=revision+1,updated_at=now() WHERE id=%s",(action=="archive",note_id))
        else: abort(400)
        audit_change(conn,"note_"+action,str(note_id))
    return redirect("/comments")

@app.route("/comments")
@auth
def comments_page():
    clan,e=api(clanpath())
    members=sorted(clan.get("memberList",[]),key=lambda m:m.get("name","").casefold())
    names={m["tag"]:m["name"] for m in members}
    notes=[]; legacy=[]; versions={}; db_error=""
    try:
        with db() as conn:
            comments_init(conn)
            ultimate_notes_init(conn)
            legacy=conn.execute("SELECT tag,comment FROM player_comments WHERE comment<>'' ORDER BY tag").fetchall()
            notes=[r[0] for r in conn.execute("SELECT to_jsonb(n) FROM chief_notes n ORDER BY archived,pinned DESC,CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END,updated_at DESC").fetchall()]
            for note_id,snapshot,actor,when in conn.execute("SELECT note_id,snapshot,actor,changed_at AT TIME ZONE 'America/Toronto' FROM chief_note_versions ORDER BY revision DESC").fetchall():
                versions.setdefault(note_id,[]).append(dict(snapshot=snapshot,actor=actor,when=when))
    except Exception:
        db_error="Commentaires temporairement indisponibles."
    categories=sorted({n["category"] for n in notes},key=str.casefold)
    response=page("""<div class="hero"><div class="eyebrow">V21.5 · COMMENTAIRES DES CHEFS</div><h2>Centre de suivi des joueurs</h2><p>Notes privées partagées entre chefs connectés</p></div><p class="warn">{{e or ""}} {{db_error}}</p><section><h2>Nouvelle note</h2>{% if not db_error and not e %}<form method="post" action="/comments/ultimate"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="create"><label>Joueur<select name="tag" required>{% for m in members %}<option value="{{m.tag}}">{{m.name}}</option>{% endfor %}</select></label><label>Catégorie<input name="category" maxlength="60" list="noteCategories" required></label><datalist id="noteCategories">{% for cat in categories+["Guerres","Progression","Comportement","Félicitations"] %}<option value="{{cat}}">{% endfor %}</datalist><label>Priorité<select name="priority">{% for key,label in priorities.items() %}<option value="{{key}}" {% if key=="normal" %}selected{% endif %}>{{label}}</option>{% endfor %}</select></label><textarea name="body" maxlength="2000" required placeholder="Commentaire"></textarea><button>Ajouter</button></form>{% endif %}</section><section><h2>Notes de suivi</h2><input id="notes-q" placeholder="Joueur, auteur ou contenu"><select id="notes-cat"><option value="">Toutes catégories</option>{% for cat in categories %}<option>{{cat}}</option>{% endfor %}</select><select id="notes-prio"><option value="">Toutes priorités</option>{% for key,label in priorities.items() %}<option value="{{key}}">{{label}}</option>{% endfor %}</select><select id="notes-state"><option value="active">Actives</option><option value="archived">Archivées</option><option value="">Toutes</option></select>{% for n in notes %}<article class="ultimate-note" data-cat="{{n.category}}" data-prio="{{n.priority}}" data-state="{{'archived' if n.archived else 'active'}}" style="background:#3a475b;border:1px solid #394457;border-radius:12px;padding:16px;margin:12px 0"><h3>{{"📌 " if n.pinned else ""}}{{names.get(n.tag,n.tag)}} · {{priorities.get(n.priority,n.priority)}}</h3><p>{{n.category}} · {{n.author}} · {{n.created_at}} UTC</p><p style="white-space:pre-wrap">{{n.body}}</p><form method="post" action="/comments/ultimate"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="id" value="{{n.id}}"><input type="hidden" name="revision" value="{{n.revision}}"><button name="action" value="{{'unpin' if n.pinned else 'pin'}}">{{"Désépingler" if n.pinned else "Épingler"}}</button><button name="action" value="{{'restore' if n.archived else 'archive'}}">{{"Restaurer" if n.archived else "Archiver"}}</button></form><details><summary>Modifier</summary><form method="post" action="/comments/ultimate"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="id" value="{{n.id}}"><input type="hidden" name="revision" value="{{n.revision}}"><input type="hidden" name="action" value="edit"><input name="category" maxlength="60" value="{{n.category}}" required><select name="priority">{% for key,label in priorities.items() %}<option value="{{key}}" {% if key==n.priority %}selected{% endif %}>{{label}}</option>{% endfor %}</select><textarea name="body" maxlength="2000" required>{{n.body}}</textarea><button>Enregistrer</button></form></details><details><summary>Historique des modifications</summary>{% for v in versions.get(n.id,[]) %}<p>{{v.when}} (Québec) · modifié par {{v.actor}} · version {{v.snapshot.revision}}</p><p>{{v.snapshot.category}} · {{priorities.get(v.snapshot.priority)}} · épinglé : {{v.snapshot.pinned}} · archivé : {{v.snapshot.archived}}</p><p style="white-space:pre-wrap">{{v.snapshot.body}}</p>{% else %}<p>Aucune modification.</p>{% endfor %}</details></article>{% else %}<p>Aucune nouvelle note.</p>{% endfor %}</section><section><h2>Commentaires historiques</h2><p>Les anciennes notes restent intactes et accessibles dans les dossiers existants.</p>{% for tag,body in legacy %}<article><h3>{{names.get(tag,tag)}}</h3><p style="white-space:pre-wrap">{{body}}</p></article>{% endfor %}<details><summary>Modifier un commentaire historique</summary>{% for m in members %}<form method="post" action="/player-comment"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="tag" value="{{m.tag}}"><label>{{m.name}}<textarea name="comment" maxlength="500">{{legacy_map.get(m.tag,"")}}</textarea></label><button {% if db_error %}disabled{% endif %}>Enregistrer</button></form>{% endfor %}</details></section><script>(()=>{const q=document.getElementById("notes-q"),cat=document.getElementById("notes-cat"),prio=document.getElementById("notes-prio"),state=document.getElementById("notes-state");function filter(){document.querySelectorAll(".ultimate-note").forEach(n=>{n.hidden=!(n.textContent.toLowerCase().includes(q.value.toLowerCase())&&(!cat.value||n.dataset.cat===cat.value)&&(!prio.value||n.dataset.prio===prio.value)&&(!state.value||n.dataset.state===state.value))})}for(const el of [q,cat,prio,state])el.addEventListener("input",filter);filter()})();</script>""",members=members,names=names,notes=notes,legacy=legacy,legacy_map=dict(legacy),versions=versions,categories=categories,priorities={"low":"Faible","normal":"Normale","high":"Élevée","urgent":"Urgente"},e=e,db_error=db_error)
    from flask import make_response
    response=make_response(response)
    response.headers["Cache-Control"]="no-store, private"
    return response

HERO_EMBLEMS=["<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"g\" x2=\"0\" y2=\"1\"><stop stop-color=\"#a18049\"/><stop offset=\"1\" stop-color=\"#2a3140\"/></linearGradient></defs><path d=\"M32 3 59 13 55 43 32 61 9 43 5 13Z\" fill=\"url(#g)\" stroke=\"#f5c96d\" stroke-width=\"2\"/><text x=\"32\" y=\"39\" font-size=\"29\" text-anchor=\"middle\" fill=\"#fff9ed\">♛</text></svg>","<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"g\" x2=\"0\" y2=\"1\"><stop stop-color=\"#b66ac9\"/><stop offset=\"1\" stop-color=\"#2a3140\"/></linearGradient></defs><path d=\"M32 3 59 13 55 43 32 61 9 43 5 13Z\" fill=\"url(#g)\" stroke=\"#f5c96d\" stroke-width=\"2\"/><text x=\"32\" y=\"39\" font-size=\"29\" text-anchor=\"middle\" fill=\"#fff9ed\">🏹</text></svg>","<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"g\" x2=\"0\" y2=\"1\"><stop stop-color=\"#779ec9\"/><stop offset=\"1\" stop-color=\"#2a3140\"/></linearGradient></defs><path d=\"M32 3 59 13 55 43 32 61 9 43 5 13Z\" fill=\"url(#g)\" stroke=\"#f5c96d\" stroke-width=\"2\"/><text x=\"32\" y=\"39\" font-size=\"29\" text-anchor=\"middle\" fill=\"#fff9ed\">翼</text></svg>","<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"g\" x2=\"0\" y2=\"1\"><stop stop-color=\"#a88ce0\"/><stop offset=\"1\" stop-color=\"#2a3140\"/></linearGradient></defs><path d=\"M32 3 59 13 55 43 32 61 9 43 5 13Z\" fill=\"url(#g)\" stroke=\"#f5c96d\" stroke-width=\"2\"/><text x=\"32\" y=\"39\" font-size=\"29\" text-anchor=\"middle\" fill=\"#fff9ed\">✦</text></svg>","<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"g\" x2=\"0\" y2=\"1\"><stop stop-color=\"#5ca6c7\"/><stop offset=\"1\" stop-color=\"#2a3140\"/></linearGradient></defs><path d=\"M32 3 59 13 55 43 32 61 9 43 5 13Z\" fill=\"url(#g)\" stroke=\"#f5c96d\" stroke-width=\"2\"/><text x=\"32\" y=\"39\" font-size=\"29\" text-anchor=\"middle\" fill=\"#fff9ed\">🛡</text></svg>","<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><defs><linearGradient id=\"g\" x2=\"0\" y2=\"1\"><stop stop-color=\"#d16b45\"/><stop offset=\"1\" stop-color=\"#2a3140\"/></linearGradient></defs><path d=\"M32 3 59 13 55 43 32 61 9 43 5 13Z\" fill=\"url(#g)\" stroke=\"#f5c96d\" stroke-width=\"2\"/><text x=\"32\" y=\"39\" font-size=\"29\" text-anchor=\"middle\" fill=\"#fff9ed\">🐉</text></svg>"]
@app.route("/hero-emblem/<int:number>.svg")
def hero_emblem(number):
    if not 0<=number<len(HERO_EMBLEMS): abort(404)
    return Response(HERO_EMBLEMS[number],mimetype="image/svg+xml",headers={"Cache-Control":"public, max-age=86400"})


@app.route("/war-intelligence")
@auth
def war_intelligence():
    month=request.args.get("month",datetime.now(timezone.utc).strftime("%Y-%m"))
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}",month): month=datetime.now(timezone.utc).strftime("%Y-%m")
    kind=request.args.get("kind","all")
    if kind not in ("all","war","cwl"): kind="all"
    size=30 if request.args.get("size")=="30" else 15
    errors=[]
    clan,e=api(clanpath())
    if e: errors.append(e)
    w,e=api(clanpath("/currentwar"))
    if not e: observe_war(w,"war")
    else: errors.append(e)
    records={}
    for k in ("war","cwl"):
        if kind not in ("all",k): continue
        for (rk,end,opp),(mo,payload) in list(monthly_observed.items()):
            if rk==k and mo==month: records[(k,end,opp)]=payload
        try:
            for payload in archive_read(k,month):
                key=(k,payload.get("endTime"),payload.get("opponent",{}).get("tag",""))
                if key not in records or payload.get("state")=="warEnded": records[key]=payload
        except Exception: errors.append("Archive permanente indisponible pour "+k)
    stats={}
    alerts=[]
    for (k,end,opp),w in records.items():
        if w.get("state")!="warEnded": continue
        for m in w.get("clan",{}).get("members",[]):
            p=stats.setdefault(m["tag"],dict(tag=m["tag"],name=m.get("name",""),attacks=0,expected=0,stars=0,damage=0,triples=0,wars=0,full=0,history=[]))
            attacks=m.get("attacks",[])
            expected=w.get("attacksPerMember",1 if k=="cwl" else 2)
            missed=max(0,expected-len(attacks))
            stars=sum(a.get("stars",0) for a in attacks)
            damage=sum(a.get("destructionPercentage",0) for a in attacks)
            p["attacks"]+=len(attacks)
            p["expected"]+=expected
            p["stars"]+=stars
            p["damage"]+=damage
            p["triples"]+=sum(a.get("stars")==3 for a in attacks)
            p["wars"]+=1
            p["full"]+=int(missed==0)
            p["history"].append(dict(date=end[:8],kind=k,opponent=w.get("opponent",{}).get("name",""),stars=stars,attacks=len(attacks),missed=missed))
            if missed: alerts.append((m.get("name",""),missed,end[:8],k))
    for p in stats.values():
        p["participation"]=100*p["attacks"]/max(1,p["expected"])
        p["reliability"]=100*p["full"]/max(1,p["wars"])
        p["average"]=p["stars"]/p["attacks"] if p["attacks"] else 0
        p["destruction"]=p["damage"]/p["attacks"] if p["attacks"] else 0
        p["triple_rate"]=100*p["triples"]/p["attacks"] if p["attacks"] else 0
    rows=sorted(stats.values(),key=lambda p:(p["stars"],p["average"],p["destruction"]),reverse=True)
    candidates=[]
    for m in clan.get("memberList",[]):
        p=stats.get(m["tag"])
        score=round(0.4*p["participation"]+0.4*p["average"]/3*100+0.2*p["reliability"],1) if p else None
        candidates.append(dict(name=m["name"],tag=m["tag"],hdv=m.get("townHallLevel",0),score=score))
    candidates.sort(key=lambda p:(p["score"] is not None,p["score"] or 0,p["hdv"]),reverse=True)
    saved_team={}
    availability={}
    from datetime import date,timedelta
    try:
        start=date.fromisoformat(month+"-01")
        end=(start.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1)
    except (ValueError,OverflowError): abort(400)
    try:
        with db() as conn:
            team_init(conn)
            roster_init(conn)
            for tag,status in conn.execute("SELECT tag,status FROM member_absences WHERE start_day<=%s AND end_day>=%s",(end,start)):
                if status=="absent" or tag not in availability: availability[tag]=status
            saved=conn.execute("SELECT payload FROM cwl_teams WHERE month=%s AND size=%s",(month,size)).fetchone()
            if saved: saved_team=saved[0]
    except Exception: errors.append("Équipe enregistrée indisponible.")
    for p in candidates: p["availability"]=availability.get(p["tag"],"unknown")
    candidates.sort(key=lambda p:p["availability"]=="absent")
    eligible=0
    for p in candidates:
        default="Indisponible" if p["availability"]=="absent" else "Titulaire" if eligible<size else "Remplaçant"
        if p["availability"]!="absent": eligible+=1
        p["status"]=saved_team.get(p["tag"],default)
    expected=sum(p["expected"] for p in rows)
    wars=sum(p["wars"] for p in rows)
    participation=100*sum(p["attacks"] for p in rows)/expected if expected else None
    reliability=100*sum(p["full"] for p in rows)/wars if wars else None
    alerts.sort(key=lambda x:x[2],reverse=True)
    return page("""<style>.wi-alert{border-left:4px solid #ef9999;background:#3a475b;padding:12px;border-radius:8px;margin:8px 0}.wi-table{overflow-x:auto}.wi-table table{min-width:650px}.wi-meter{height:6px;background:#46433e;border-radius:5px;overflow:hidden}.wi-meter span{display:block;height:100%;background:#caa254}.wi-absent{color:#ef9999}.wi-available{color:#a8cdf2}#v9team tr[data-status="Titulaire"]{background:#3a475b}#v9team tr[data-status="Indisponible"]{opacity:.75}@media(max-width:650px){.wi-table td{padding:7px}}</style><div class="hero"><div class="eyebrow">V16.5 · ANALYSE DES GUERRES</div><h2>Analyse des guerres</h2><p>Performances et préparation CWL</p></div><section><form method="get" class="filters"><label>Mois<input type="month" name="month" value="{{month}}"></label><label>Mode<select name="kind">{% for k,l in [('all','Toutes'),('war','GDC'),('cwl','CWL')] %}<option value="{{k}}" {% if k==kind %}selected{% endif %}>{{l}}</option>{% endfor %}</select></label><label>Équipe<select name="size"><option value="15">15 joueurs</option><option value="30" {% if size==30 %}selected{% endif %}>30 joueurs</option></select></label><button>Afficher</button></form><p>Guerres terminées archivées uniquement. <a href="/monthly">Collecter les guerres disponibles dans Performances mensuelles</a> (sélectionner CWL pour les ligues).</p>{% for e in errors|unique %}<p class="warn">{{e}}</p>{% endfor %}</section><div class="cards"><div class="stat">Participation<h2>{{"%.1f %%"|format(participation) if participation is not none else "—"}}</h2></div><div class="stat">Fiabilité<h2>{{"%.1f %%"|format(reliability) if reliability is not none else "—"}}</h2></div><div class="stat">Attaques<h2>{{rows|sum(attribute='attacks')}}</h2></div><div class="stat">3 étoiles<h2>{{rows|sum(attribute='triples')}}</h2></div><div class="stat">Attaques manquées<h2>{{missed}}</h2></div></div><section><h2>Classement des attaquants</h2><div class="wi-table"><table><thead><tr><th>Joueur</th><th>Étoiles</th><th>Étoiles / attaque</th><th>Destruction</th><th>3 étoiles</th><th>Participation</th><th>Fiabilité</th></tr></thead><tbody>{% for p in rows %}<tr><td><details><summary>{{p.name}}</summary>{% for h in p.history|sort(attribute='date',reverse=true) %}<p>{{h.date}} · {{h.kind}} · {{h.opponent}} · {{h.stars}} ★ · {{h.attacks}} attaques · {{h.missed}} manquées</p>{% endfor %}</details></td><td>{{p.stars}}</td><td>{{'%.2f'|format(p.average)}}</td><td>{{'%.1f'|format(p.destruction)}} %</td><td>{{p.triples}} ({{'%.1f'|format(p.triple_rate)}} %)</td><td>{{'%.1f'|format(p.participation)}} %</td><td>{{'%.1f'|format(p.reliability)}} %</td></tr>{% else %}<tr><td colspan="7">Aucun historique terminé disponible.</td></tr>{% endfor %}</tbody></table></div><small>Participation = attaques utilisées / prévues. Fiabilité = guerres avec toutes les attaques utilisées / guerres disputées.</small></section><section><h2>Alertes : attaques manquées</h2>{% for name,n,date,k in alerts %}<article class="wi-alert"><b>{{name}}</b> · {{n}} manquée(s) · {{date}} · {{k}}</article>{% else %}<p>Aucune alerte dans les archives sélectionnées.</p>{% endfor %}</section><section><h2>Équipe CWL suggérée</h2><p>Score : 40 % participation, 40 % étoiles moyennes, 20 % fiabilité. Sans historique : classement secondaire par HDV. Sélection indicative, à confirmer dans le jeu.</p><form method="post" action="/cwl-team"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="month" value="{{month}}"><input type="hidden" name="size" value="{{size}}"><input type="hidden" name="kind" value="{{kind}}"><p>Disponibilités : toute absence chevauchant le mois sélectionné est signalée. Les compositions enregistrées restent prioritaires et peuvent être modifiées.</p><div class="wi-table"><table id="v9team"><tr><th>Joueur</th><th>HDV</th><th>Score</th><th>Disponibilité</th><th>Statut</th></tr>{% for p in candidates %}<tr><td>{{p.name}}</td><td>{{p.hdv}}</td><td>{{p.score if p.score is not none else 'Sans historique'}}{% if p.score is not none %}<div class="wi-meter"><span style="width:{{p.score}}%"></span></div>{% endif %}</td><td class="wi-{{p.availability}}">{{{"absent":"Absence déclarée","available":"Disponibilité déclarée"}.get(p.availability,"Non déclarée")}}</td><td><select class="v9status" name="{{p.tag}}">{% for status in ["Titulaire","Remplaçant","Indisponible"] %}<option {% if p.status==status %}selected{% endif %}>{{status}}</option>{% endfor %}</select></td></tr>{% endfor %}</table></div><p id="v9count"></p><button id="wi-save">Enregistrer l’équipe CWL</button></form><small>Équipe conservée par mois et format.</small></section><script>(()=>{const s=Array.from(document.querySelectorAll('.v9status'));function count(){const n=s.filter(x=>x.value==='Titulaire').length;document.getElementById('v9count').textContent=n+' / {{size}} titulaires sélectionnés · '+s.filter(x=>x.value==='Remplaçant').length+' remplaçants';document.getElementById('wi-save').disabled=n!=={{size}};s.forEach(x=>x.closest('tr').dataset.status=x.value)}s.forEach(x=>x.onchange=count);count()})()</script>""",month=month,kind=kind,size=size,errors=errors,rows=rows,alerts=alerts,missed=sum(x[1] for x in alerts),candidates=candidates,participation=participation,reliability=reliability)

@app.post("/progression-goal")
@auth
def progression_goal():
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    tag=request.form.get("tag","")
    try: goal=int(request.form.get("goal",""))
    except ValueError: abort(400)
    if not 0<=goal<=100000: abort(400)
    with db() as conn:
        progression_init(conn)
        if not conn.execute("SELECT 1 FROM player_daily WHERE tag=%s LIMIT 1",(tag,)).fetchone(): abort(400)
        conn.execute("CREATE TABLE IF NOT EXISTS progression_goals (tag text PRIMARY KEY, goal integer NOT NULL CHECK(goal>=0))")
        conn.execute("INSERT INTO progression_goals VALUES (%s,%s) ON CONFLICT(tag) DO UPDATE SET goal=EXCLUDED.goal",(tag,goal))
        audit_change(conn,"objectif",tag)
    return redirect("/progression")

_roster_lock=threading.Lock()
_roster_last=0
_roster_busy=False
_roster_pool=ThreadPoolExecutor(max_workers=1)
def roster_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS member_roster(tag text PRIMARY KEY,name text NOT NULL,first_seen timestamptz NOT NULL DEFAULT now(),joined_at timestamptz NOT NULL DEFAULT now(),last_seen timestamptz NOT NULL DEFAULT now(),active boolean NOT NULL DEFAULT true,watch boolean NOT NULL DEFAULT false,account_type text NOT NULL DEFAULT 'unknown',main_tag text)")
    conn.execute("CREATE TABLE IF NOT EXISTS member_events(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,tag text NOT NULL,name text NOT NULL,event text NOT NULL,observed_at timestamptz NOT NULL DEFAULT now())")
    conn.execute("CREATE TABLE IF NOT EXISTS member_note_history(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,tag text NOT NULL,author text NOT NULL,note text NOT NULL,observed_at timestamptz NOT NULL DEFAULT now())")
    conn.execute("CREATE TABLE IF NOT EXISTS member_absences(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,tag text NOT NULL,start_day date NOT NULL,end_day date NOT NULL,status text NOT NULL, CHECK(end_day>=start_day))")
def save_roster(members):
    global _roster_last,_roster_busy
    try:
        entry=cache.get(clanpath())
        if not entry or entry[1].get("memberList") is not members or time.monotonic()-entry[0]>=300: return
        with db() as conn:
            roster_init(conn)
            conn.execute("SELECT pg_advisory_xact_lock(217311)")
            old=dict(conn.execute("SELECT tag,active FROM member_roster").fetchall())
            current={m["tag"]:m["name"] for m in members}
            for tag,name in current.items():
                if tag not in old or not old[tag]:
                    conn.execute("INSERT INTO member_events(tag,name,event) VALUES (%s,%s,%s)",(tag,name,"baseline" if not old else "arrival"))
                conn.execute("INSERT INTO member_roster(tag,name) VALUES (%s,%s) ON CONFLICT(tag) DO UPDATE SET name=EXCLUDED.name,last_seen=now(),joined_at=CASE WHEN member_roster.active THEN member_roster.joined_at ELSE now() END,active=true",(tag,name))
            for tag,active in old.items():
                if active and tag not in current:
                    conn.execute("INSERT INTO member_events(tag,name,event) SELECT tag,name,'departure' FROM member_roster WHERE tag=%s",(tag,))
                    conn.execute("UPDATE member_roster SET active=false WHERE tag=%s",(tag,))
        with _roster_lock: _roster_last=time.monotonic()
    except Exception: app.logger.warning("Roster snapshot failed")
    finally:
        with _roster_lock: _roster_busy=False
def queue_roster(members):
    global _roster_busy
    entry=cache.get(clanpath())
    if not entry or entry[1].get("memberList") is not members or time.monotonic()-entry[0]>=300: return
    if entry[1].get("members")!=len(members) or not members: return
    if any(not isinstance(m,dict) or not m.get("tag") or not m.get("name") for m in members): return
    if len({m["tag"] for m in members})!=len(members): return
    with _roster_lock:
        if _roster_busy or (_roster_last and time.monotonic()-_roster_last<900): return
        _roster_busy=True
        _roster_pool.submit(save_roster,members)

@app.route("/members",methods=["GET","POST"])
@auth
def members_management():
    from datetime import date
    if request.method=="POST":
        if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
        tag=request.form.get("tag","")
        action=request.form.get("action","")
        with db() as conn:
            roster_init(conn)
            if not conn.execute("SELECT 1 FROM member_roster WHERE tag=%s",(tag,)).fetchone(): abort(400)
            if action=="settings":
                account=request.form.get("account","unknown")
                main=request.form.get("main_tag","") or None
                if account not in ("unknown","main","secondary"): abort(400)
                if account!="secondary": main=None
                if main and (main==tag or not conn.execute("SELECT 1 FROM member_roster WHERE tag=%s",(main,)).fetchone()): abort(400)
                conn.execute("UPDATE member_roster SET watch=%s,account_type=%s,main_tag=%s WHERE tag=%s",(request.form.get("watch")=="1",account,main,tag))
            elif action=="absence":
                try:
                    start=date.fromisoformat(request.form.get("start",""))
                    end=date.fromisoformat(request.form.get("end",""))
                except ValueError: abort(400)
                status=request.form.get("status","")
                if end<start or status not in ("absent","available"): abort(400)
                conn.execute("INSERT INTO member_absences(tag,start_day,end_day,status) VALUES (%s,%s,%s,%s)",(tag,start,end,status))
            elif action=="delete":
                try: aid=int(request.form.get("id",""))
                except ValueError: abort(400)
                conn.execute("DELETE FROM member_absences WHERE id=%s AND tag=%s",(aid,tag))
            else: abort(400)
            audit_change(conn,action,tag)
        return redirect("/members")
    clan,e=api(clanpath())
    if not e and clan.get("tag")==TAG and isinstance(clan.get("memberList"),list): queue_roster(clan["memberList"])
    rows=[];events=[];notes=[];absences=[];error=e or ""
    try:
        with db() as conn:
            roster_init(conn)
            rows=conn.execute("SELECT tag,name,active,watch,account_type,main_tag,joined_at::date,last_seen::date FROM member_roster ORDER BY active DESC,lower(name)").fetchall()
            events=conn.execute("SELECT name,event,observed_at AT TIME ZONE 'America/Toronto' FROM member_events ORDER BY id DESC LIMIT 300").fetchall()
            notes=conn.execute("SELECT COALESCE(r.name,h.tag),h.author,h.note,h.observed_at AT TIME ZONE 'America/Toronto' FROM member_note_history h LEFT JOIN member_roster r ON r.tag=h.tag ORDER BY h.id DESC LIMIT 300").fetchall()
            absences=conn.execute("SELECT a.id,a.tag,r.name,a.start_day,a.end_day,a.status FROM member_absences a JOIN member_roster r ON r.tag=a.tag ORDER BY a.start_day DESC LIMIT 300").fetchall()
    except Exception: error="Base de gestion temporairement indisponible."
    import calendar
    from zoneinfo import ZoneInfo
    today=datetime.now(ZoneInfo("America/Toronto")).date()
    month=request.args.get("month",today.strftime("%Y-%m"))
    try:
        first=date.fromisoformat(month+"-01")
        if not 1900<=first.year<=9998: raise ValueError()
    except ValueError:
        first=today.replace(day=1)
    month=first.strftime("%Y-%m")
    last=first.replace(day=calendar.monthrange(first.year,first.month)[1])
    live={m["tag"]:m for m in clan.get("memberList",[])}
    snapshots={}
    note_by={}
    try:
        with db() as conn:
            progression_init(conn)
            snapshots=dict(conn.execute("SELECT DISTINCT ON(tag) tag,levels FROM player_daily ORDER BY tag,day DESC").fetchall())
            for tag,author,note,when in conn.execute("SELECT tag,author,note,observed_at AT TIME ZONE 'America/Toronto' FROM member_note_history ORDER BY id DESC LIMIT 1000").fetchall():
                note_by.setdefault(tag,[]).append((author,note,when))
            absences=conn.execute("SELECT a.id,a.tag,r.name,a.start_day,a.end_day,a.status FROM member_absences a JOIN member_roster r ON r.tag=a.tag WHERE a.start_day<=%s AND a.end_day>=%s ORDER BY a.start_day",(last,first)).fetchall()
            today_abs=conn.execute("SELECT tag,status FROM member_absences WHERE start_day<=%s AND end_day>=%s",(today,today)).fetchall()
    except Exception:
        today_abs=[]
        error=error or "Certaines données historiques sont indisponibles."
    roles={"leader":"Chef","coLeader":"Chef adjoint","admin":"Aîné","member":"Membre"}
    names={r[0]:r[1] for r in rows}
    limits=custom_limits()
    cards=[]
    for tag,name,active,watch,account,main,joined,seen in rows:
        m=live.get(tag,{})
        levels=snapshots.get(tag,{})
        th=m.get("townHallLevel",levels.get("HDV"))
        maximum=limits.get(th)
        vals=[levels.get("heroes|home|"+n,0) for n in HERO_NAMES]
        percent=round(100*sum(min(v,l) for v,l in zip(vals,maximum))/sum(maximum),1) if maximum and levels and levels.get("HDV")==th else None
        states=[s for t,s in today_abs if t==tag]
        status="Absent" if "absent" in states else "Disponible" if "available" in states else "Non déclaré"
        days=max(0,(today-joined).days)
        cards.append(dict(tag=tag,name=name,active=active,watch=watch,account=account,main=main,main_name=names.get(main,""),children=[r[1] for r in rows if r[5]==tag],joined=joined,seen=seen,days=days,th=th,role=roles.get(m.get("role"),"Non connu"),role_key=m.get("role","unknown"),percent=percent,status=status,notes=note_by.get(tag,[])))
    cards.sort(key=lambda p:(not p["active"],(p["main_name"] or p["name"]).casefold(),p["account"]=="secondary",p["name"].casefold()))
    weeks=[[dict(day=d,entries=[a for a in absences if a[3]<=date(first.year,first.month,d)<=a[4]]) if d else None for d in week] for week in calendar.monthcalendar(first.year,first.month)]
    return page("""<style>.cm-tabs,.cm-filters{display:flex;gap:8px;flex-wrap:wrap;margin:16px 0;align-items:center}.cm-tabs button[aria-selected=true]{background:#a18049;color:#1f1f1e}.cm-filters input,.cm-filters select{margin:0;max-width:220px}.cm-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(245px,1fr));gap:14px}.cm-card{background:linear-gradient(145deg,#2f2d2b,#252423);border:1px solid #394457;border-radius:14px;padding:16px;min-width:0}.cm-profile{display:inline-block;padding-block:5px;text-decoration:underline;text-underline-offset:3px}.cm-grid:not(.cm-compact) .cm-card{display:flex;flex-direction:column}.cm-grid:not(.cm-compact) .cm-card>button{margin-top:auto}.cm-card progress{margin-bottom:10px}.cm-head h3{font-size:1.25rem}.cm-hdv img{width:64px;height:64px}.cm-card h3{margin:0;overflow-wrap:anywhere}.cm-card[data-role=leader]{border-color:#f5c96d}.cm-card[data-role=coLeader]{border-color:#a97bcb}.cm-card[data-role=admin]{border-color:#629dc2}.cm-head{display:flex;gap:12px;align-items:center}.cm-hdv{background:#3a475b;color:#ffe8b7;padding:10px;border-radius:10px;text-align:center;min-width:52px}.cm-meta{font-size:12px;color:#c9c0b1}.cm-status{font-size:13px;margin:10px 0}.cm-card progress{height:10px}.cm-card button{margin-top:8px;width:100%}.cm-compact{grid-template-columns:1fr}.cm-compact .cm-card{display:grid;grid-template-columns:2fr 1fr 1fr auto;gap:10px;align-items:center}.cm-compact .cm-card button{width:auto}.cm-calendar{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:5px}.cm-day{min-height:85px;background:#3a475b;border-radius:8px;padding:7px;overflow-wrap:anywhere}.cm-day small{display:block;font-size:11px}.cm-event{border-left:2px solid #caa254;padding:10px 16px;margin:8px 0;background:#3a475b;border-radius:0 8px 8px 0}.cm-dialog{background:#3a475b;color:#fff6e5;border:1px solid #caa254;border-radius:14px;width:min(620px,94vw);max-height:85vh;overflow:auto}.cm-dialog::backdrop{background:#000b}.cm-dialog form{margin:12px 0}.cm-dialog input[type=checkbox]{display:inline;width:auto}.cm-dialog select{max-width:100%}.cm-hidden,[hidden]{display:none!important}@media(max-width:700px){.cm-compact .cm-card{display:block}.cm-day{min-height:55px;padding:3px}.cm-day small{font-size:9px}.cm-grid{grid-template-columns:1fr}}</style><div class="hero"><div class="eyebrow">V15 · GESTION DU CLAN</div><h2>Gestion du clan</h2><p>Effectifs · Organisation · Disponibilités</p></div><p class="warn">{{error}}</p><div class="cards">{% for label,value in stats %}<div class="stat">{{label}}<h2>{{value}}</h2></div>{% endfor %}</div><div class="cm-tabs" data-section-tabs role="tablist" aria-label="Gestion du clan">{% for key,label in [('active','Effectifs'),('calendar','Calendrier'),('former','Anciens membres'),('history','Historique')] %}<button type="button" role="tab" data-tab="{{key}}" aria-selected="{{'true' if key==initial else 'false'}}">{{label}}</button>{% endfor %}</div><div id="cm-filters" class="cm-filters"><input id="cm-search" placeholder="Rechercher un joueur ou un tag"><select id="cm-hdv"><option value="">Tous les HDV</option>{% for h in hdvs %}<option>{{h}}</option>{% endfor %}</select><select id="cm-role"><option value="">Tous les rôles</option>{% for role in roles %}<option>{{role}}</option>{% endfor %}</select><select id="cm-status"><option value="">Tous les statuts</option><option>Absent</option><option>Disponible</option><option>Non déclaré</option><option>À surveiller</option></select><button type="button" id="cm-view">Vue compacte</button></div>{% for active,key in [(true,'active'),(false,'former')] %}<div data-panel="{{key}}" class="cm-grid" {% if key!=initial %}hidden{% endif %}>{% for p in cards if p.active==active %}<article class="cm-card" data-name="{{p.name}} {{p.tag}} {{p.main_name}}" data-hdv="{{p.th or ''}}" data-role="{{p.role_key}}" data-role-label="{{p.role}}" data-status="{{p.status}}" data-watch="{{'1' if p.watch else '0'}}"><div class="cm-head"><div class="cm-hdv">{% if p.th is number and 1<=p.th<=19 %}<img width="48" height="48" style="display:block;object-fit:contain;margin:auto" loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="" onerror="this.hidden=true;this.style.display='none'" src="https://raw.githubusercontent.com/ClashKingInc/ClashKingAssets/996a639ec887560bead815f76bc3942d1c931930/assets/buildings/home-village/town_hall/level_{{p.th}}.webp">{% endif %}<small>HDV</small> <b>{{p.th or '—'}}</b></div><div><h3>{% if p.active %}<a class="cm-profile" href="{{url_for('player',tag=p.tag.lstrip('#'))}}" aria-label="Ouvrir la fiche de {{p.name}}">{{p.name}}</a>{% else %}{{p.name}}{% endif %}</h3><span class="cm-meta">{{p.role}} · {{ {'unknown':'Non défini','main':'Principal','secondary':'Secondaire'}[p.account] }}</span><br><span style="color:{{'#ef9999' if p.status=='Absent' else '#a8cdf2' if p.status=='Disponible' else '#c9c0b1'}}">● CWL : {{p.status}}</span><br><small>{{p.tag}}</small></div></div><div class="cm-status">{% if p.watch %}<br><span style="color:#f5c96d">⚠ À surveiller</span>{% endif %}<br><small>Ancienneté observée : {{p.days}} j ({{p.days//30}} mois env.)</small>{% if p.main_name %}<br><small>↳ Principal : {{p.main_name}}</small>{% endif %}{% if p.children %}<br><small>Secondaires : {{p.children|join(', ')}}</small>{% endif %}</div><div><small>Développement des héros : {{p.percent if p.percent is not none else '—'}}{% if p.percent is not none %} %{% endif %}</small>{% if p.percent is not none %}<progress value="{{p.percent}}" max="100"></progress>{% endif %}</div><button type="button" data-dialog="cm-{{p.tag|replace('#','')}}">Gérer le membre</button></article>{% else %}<p>Aucun membre enregistré dans cette section.</p>{% endfor %}</div>{% endfor %}<section data-panel="calendar" {% if initial!='calendar' %}hidden{% endif %}><h2>Calendrier des disponibilités</h2><form method="get"><input type="hidden" name="tab" value="calendar"><input type="month" name="month" value="{{month}}" required><button>Afficher</button></form><div class="cm-calendar">{% for d in ['Lun','Mar','Mer','Jeu','Ven','Sam','Dim'] %}<b>{{d}}</b>{% endfor %}{% for week in weeks %}{% for cell in week %}<div class="cm-day">{% if cell %}<b>{{cell.day}}</b>{% for a in cell.entries %}<small style="color:{{'#ef9999' if a[5]=='absent' else '#a8cdf2'}}">{{a[2]}}</small>{% endfor %}{% endif %}</div>{% endfor %}{% endfor %}</div><h3>Périodes enregistrées</h3>{% for id,tag,name,start,end,status in absences %}<div class="cm-event">{{name}} · {{start}} → {{end}} · {{'Absent' if status=='absent' else 'Disponible'}}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="tag" value="{{tag}}"><input type="hidden" name="action" value="delete"><input type="hidden" name="id" value="{{id}}"><button>Retirer</button></form></div>{% endfor %}</section><section data-panel="history" {% if initial!='history' %}hidden{% endif %}><h2>Chronologie du clan</h2>{% for name,event,when in events %}<div class="cm-event"><small>{{when.strftime('%Y-%m-%d %H:%M')}}</small><br><b>{{name}}</b> · {{ {'baseline':'Premier relevé','arrival':'Arrivée observée','departure':'Départ observé'}[event] }}</div>{% endfor %}</section>{% for p in cards %}<dialog class="cm-dialog" id="cm-{{p.tag|replace('#','')}}"><button type="button" data-close style="float:right">Fermer</button><h2>{{p.name}}</h2><p>{{p.tag}} · Depuis {{p.joined}}</p>{% if p.active %}<a href="{{url_for('player',tag=p.tag.lstrip('#'))}}">Profil complet</a>{% endif %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="tag" value="{{p.tag}}"><input type="hidden" name="action" value="settings"><label><input type="checkbox" name="watch" value="1" {% if p.watch %}checked{% endif %}> À surveiller</label><label>Type de compte<select name="account">{% for k,l in [('unknown','Non défini'),('main','Principal'),('secondary','Secondaire')] %}<option value="{{k}}" {% if p.account==k %}selected{% endif %}>{{l}}</option>{% endfor %}</select></label><label>Compte principal<select name="main_tag"><option value="">Non défini</option>{% for r in cards if r.tag!=p.tag %}<option value="{{r.tag}}" {% if p.main==r.tag %}selected{% endif %}>{{r.name}}</option>{% endfor %}</select></label><button>Enregistrer</button></form><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="tag" value="{{p.tag}}"><input type="hidden" name="action" value="absence"><label>Du<input type="date" name="start" required></label><label>Au<input type="date" name="end" required></label><select name="status"><option value="absent">Absent</option><option value="available">Disponible</option></select><button>Ajouter au calendrier</button></form><h3>Historique des commentaires</h3><a href="/comments">Modifier les commentaires</a>{% for author,note,when in p.notes %}<div class="cm-event"><small>{{when}} · {{author}}</small><p>{{note or '(effacé)'}}</p></div>{% else %}<p>Aucun historique enregistré.</p>{% endfor %}</dialog>{% endfor %}<small>Ancienneté depuis le premier relevé observé. Développement issu du dernier relevé enregistré. Disponibilité déclarative; une absence prime sur une disponibilité contradictoire.</small><script>(()=>{const q=id=>document.getElementById(id);let tab={{initial|tojson}};function filter(){const s=q('cm-search').value.toLowerCase(),h=q('cm-hdv').value,r=q('cm-role').value,t=q('cm-status').value;document.querySelectorAll('.cm-card').forEach(c=>c.hidden=!(c.dataset.name.toLowerCase().includes(s)&&(!h||c.dataset.hdv===h)&&(!r||c.dataset.roleLabel===r)&&(!t||(t==='À surveiller'?c.dataset.watch==='1':c.dataset.status===t))))}function show(t){tab=t;document.querySelectorAll('[data-panel]').forEach(p=>p.hidden=p.dataset.panel!==t);document.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-selected',String(b.dataset.tab===t)));q('cm-filters').hidden=!['active','former'].includes(t)}document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>show(b.dataset.tab));['cm-search','cm-hdv','cm-role','cm-status'].forEach(id=>q(id).addEventListener('input',filter));q('cm-view').onclick=()=>{document.querySelectorAll('.cm-grid').forEach(g=>g.classList.toggle('cm-compact'));q('cm-view').textContent=document.querySelector('.cm-grid').classList.contains('cm-compact')?'Vue grille':'Vue compacte'};document.querySelectorAll('[data-dialog]').forEach(b=>b.onclick=()=>q(b.dataset.dialog).showModal());document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close());show(tab)})()</script>""",cards=cards,events=events,absences=absences,error=error,month=month,weeks=weeks,initial="calendar" if request.args.get("tab")=="calendar" else "active",hdvs=sorted({p["th"] for p in cards if p["th"] is not None},reverse=True),roles=list(roles.values())+["Non connu"],stats=[("Membres actifs",sum(p["active"] for p in cards)),("Disponibles",sum(p["active"] and p["status"]=="Disponible" for p in cards)),("Absents",sum(p["active"] and p["status"]=="Absent" for p in cards)),("À surveiller",sum(p["active"] and p["watch"] for p in cards))])

@app.route("/strategic-assistant")
@auth
def strategic_assistant():
    from datetime import timedelta
    today=datetime.now(timezone.utc).date()
    clan,error=api(clanpath())
    members={m["tag"]:m for m in clan.get("memberList",[])} if not error else {}
    snapshots={}; wars={}; watched=set(); errors=[]; absences={}; missed_events=[]; loaded=set()
    if error: errors.append(error)
    queries=[
        ("progression","SELECT tag,day,levels FROM player_daily WHERE day BETWEEN %s AND %s ORDER BY tag,day",(today-timedelta(days=30),today)),
        ("guerres","SELECT kind,payload FROM war_archive WHERE payload->>'state'='warEnded' AND end_time >= %s AND end_time < %s",((today-timedelta(days=30)).strftime("%Y%m%d"),(today+timedelta(days=1)).strftime("%Y%m%d"))),
        ("surveillance","SELECT tag FROM member_roster WHERE active AND watch",()),
        ("disponibilités","SELECT tag,start_day,end_day,status FROM member_absences WHERE end_day >= %s",(today-timedelta(days=32),))]
    try:
        with db() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            for key,sql,args in queries:
                try:
                    with conn.transaction():
                        rows=conn.execute(sql,args).fetchall()
                    if key=="progression":
                        for tag,day,levels in rows:
                            if tag in members and isinstance(levels,dict): snapshots.setdefault(tag,[]).append((day,levels))
                    elif key=="surveillance": watched={r[0] for r in rows}
                    elif key=="disponibilités":
                        for tag,start,end,status in rows: absences.setdefault(tag,[]).append((start,end,status))
                    else:
                        for kind,w in rows:
                            for m in w.get("clan",{}).get("members",[]):
                                if m.get("tag") not in members: continue
                                p=wars.setdefault(m["tag"],dict(wars=0,used=0,expected=0,stars=0,missed=0))
                                attacks=m.get("attacks",[])
                                expected=w.get("attacksPerMember",1 if kind=="cwl" else 2)
                                p["wars"]+=1
                                p["used"]+=len(attacks)
                                p["expected"]+=expected
                                p["stars"]+=sum(a.get("stars",0) for a in attacks)
                                missed=max(0,expected-len(attacks))
                                p["missed"]+=missed
                                if missed: missed_events.append((m["tag"],kind,w.get("startTime",""),w.get("endTime",""),missed,w.get("opponent",{}).get("name","")))
                    loaded.add(key)
                except Exception: errors.append("Source indisponible : "+key)
    except Exception: errors.append("Connexion aux archives indisponible.")
    categories={"promotion":[],"watch":[],"inactive":[],"progress":[]}
    for tag,m in members.items():
        name=m.get("name",tag)
        w=wars.get(tag)
        days=snapshots.get(tag,[])
        gains=0
        for (_,prev),(_,cur) in zip(days,days[1:]):
            gains+=sum(max(0,v-prev[k]) for k,v in cur.items() if k in prev and isinstance(v,int) and isinstance(prev[k],int))
        def add(key,reason,value):
            categories[key].append(dict(tag=tag.lstrip("#"),name=name,reason=reason,value=value))
        if w and w["wars"]>=5 and w["missed"]==0 and w["used"] and w["stars"]/w["used"]>=2.5 and m.get("role") in ("member","admin") and tag not in watched and not errors:
            add("promotion","Au moins 5 guerres, aucune attaque manquée, moyenne ≥ 2,5 étoiles.",w["stars"]/w["used"])
        if tag in watched: add("watch","Surveillance déjà déclarée par les chefs.",0)
        if w and w["missed"]>=2: add("watch",str(w["missed"])+" attaques manquées dans les archives récentes.",w["missed"])
        if len(days)>=2 and days[-1][0]>=today-timedelta(days=2) and days[-1][0]-days[0][0]>=timedelta(days=14):
            recent=[(day,levels) for day,levels in days if day>=today-timedelta(days=14)]
            if len(recent)>=2 and recent[-1][0]-recent[0][0]>=timedelta(days=12):
                changed=any(cur.get(k,0)>v for (_,prev),(_,cur) in zip(recent,recent[1:]) for k,v in prev.items() if k in cur and isinstance(v,int) and isinstance(cur[k],int))
                if not changed: add("inactive","Aucun gain observé sur les relevés récents (fenêtre de 14 jours). Ne prouve pas une absence de connexion.",0)
        if len(days)>=2 and days[-1][0]>=today-timedelta(days=2) and gains>=20: add("progress",str(gains)+" niveaux gagnés sur les relevés des 30 derniers jours.",gains)
    for items in categories.values(): items.sort(key=lambda p:(-p["value"],p["name"].casefold()))
    from datetime import date
    from zoneinfo import ZoneInfo
    local_today=datetime.now(ZoneInfo("America/Toronto")).date()
    try:
        start=date.fromisoformat(request.args.get("start",local_today.isoformat()))
        end=start+timedelta(days=6)
    except (ValueError,OverflowError): abort(400)
    if start<local_today-timedelta(days=30) or start>local_today+timedelta(days=365): abort(400)
    size=30 if request.args.get("size")=="30" else 15
    def availability(tag,first,last):
        if "disponibilités" not in loaded: return "Inconnue"
        periods=absences.get(tag,[])
        if any(s<=last and e>=first and status=="absent" for s,e,status in periods): return "Absent"
        if all(any(s<=first+timedelta(days=i)<=e and status=="available" for s,e,status in periods) for i in range((last-first).days+1)): return "Disponible"
        return "Non déclarée"
    candidates=[]; priorities=[]; missed_rows=[]
    limits_by_hdv=custom_limits()
    for tag,m in members.items():
        w=wars.get(tag,{})
        used=w.get("used",0); expected=w.get("expected",0)
        score=60*min(1,used/expected)+40*w["stars"]/(3*used) if w.get("wars",0)>=3 and used and expected and "guerres" in loaded else None
        status=availability(tag,start,end)
        candidates.append(dict(tag=tag.lstrip("#"),name=m.get("name",tag),hdv=m.get("townHallLevel",0),score=score,status=status,used=used,expected=expected))
        days=snapshots.get(tag,[])
        if days and days[-1][0]>=today-timedelta(days=2):
            day,levels=days[-1]
            limits=limits_by_hdv.get(levels.get("HDV"))
            if limits and levels.get("HDV")==m.get("townHallLevel"):
                for name,label,limit in zip(HERO_NAMES,HERO_LABELS,limits):
                    level=levels.get("heroes|home|"+name)
                    if isinstance(level,int) and limit>level:
                        priorities.append(dict(tag=tag.lstrip("#"),name=m.get("name",tag),hero=label,level=level,limit=limit,gap=limit-level,day=day))
    candidates.sort(key=lambda p:(p["status"]!="Disponible",p["score"] is None,-(p["score"] or 0),-p["hdv"],p["name"].casefold()))
    eligible=[p for p in candidates if p["status"]!="Absent" and p["score"] is not None and "disponibilités" in loaded and "guerres" in loaded]
    for p in candidates:
        p["selection"]="Indisponible" if p["status"]=="Absent" else "À confirmer"
    for i,p in enumerate(eligible): p["selection"]="Titulaire proposé" if i<size else "Remplaçant proposé"
    priorities.sort(key=lambda p:(-p["gap"],p["name"].casefold(),p["hero"]))
    for tag,kind,begin,finish,count,opponent in missed_events:
        try:
            first=datetime.strptime(begin,"%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc).astimezone(ZoneInfo("America/Toronto")).date()
            last=datetime.strptime(finish,"%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc).astimezone(ZoneInfo("America/Toronto")).date()
            status=availability(tag,first,last) if first<=last and (last-first).days<=7 else "Inconnue"
        except (ValueError,OverflowError): status="Inconnue"
        missed_rows.append(dict(tag=tag.lstrip("#"),name=members[tag].get("name",tag),kind=kind,day=finish[:8],count=count,opponent=opponent,status=status))
    missed_rows.sort(key=lambda p:p["day"],reverse=True)
    member_count=len(members)
    expected_total=sum(w["expected"] for w in wars.values())
    used_total=sum(w["used"] for w in wars.values())
    stars_total=sum(w["stars"] for w in wars.values())
    participation=100*min(1,used_total/expected_total) if expected_total and "guerres" in loaded else None
    quality=stars_total/used_total if used_total and "guerres" in loaded else None
    confirmed=sum(p["status"]=="Disponible" for p in eligible)
    proposed=min(size,len(eligible))
    confirmed_slots=min(size,confirmed)
    recent_count=sum(bool(days and days[-1][0]>=today-timedelta(days=2)) for days in snapshots.values())
    coverage=100*recent_count/member_count if member_count and "progression" in loaded else None
    missed_total=sum(p["count"] for p in missed_rows) if "guerres" in loaded else None
    missed_overlap=sum(p["count"] for p in missed_rows if p["status"]=="Absent") if "guerres" in loaded and "disponibilités" in loaded else None
    strengths=[]; weaknesses=[]; actions=[]
    def action(priority,title,detail,target):
        actions.append(dict(priority=priority,title=title,detail=detail,target=target))
    if errors or not member_count or participation is None or coverage is None or coverage<80:
        action(1,"Vérifier la couverture des données","Contrôler les archives et les relevés avant de prendre une décision.","sa-coverage")
    if participation is not None:
        if participation>=95: strengths.append("Participation aux guerres élevée : au moins 95 % des attaques prévues.")
        elif participation<85:
            weaknesses.append("Participation aux guerres sous 85 %.")
            action(1,"Examiner les attaques manquées","Consulter les événements et les absences déclarées.","sa-missed")
    if quality is not None and quality>=2.5: strengths.append("Moyenne d'au moins 2,5 étoiles par attaque.")
    if quality is not None and quality<2: weaknesses.append("Moyenne inférieure à 2 étoiles par attaque.")
    if "guerres" in loaded and "disponibilités" in loaded and member_count:
        if confirmed_slots==size: strengths.append("Effectif CWL évalué et disponible pour toutes les places.")
        else:
            weaknesses.append(str(size-confirmed_slots)+" places CWL sans disponibilité confirmée parmi les candidats évaluables.")
            action(1,"Confirmer la composition CWL","Vérifier les disponibilités et compléter les places manquantes.","sa-cwl")
    else: action(1,"Vérifier les sources CWL","Les données nécessaires à la sélection ne sont pas toutes disponibles.","sa-cwl")
    if missed_total and not any(x["target"]=="sa-missed" for x in actions):
        action(2,"Revoir les attaques manquées",str(missed_total)+" attaques manquées observées, sans conclusion automatique sur les joueurs.","sa-missed")
    if priorities:
        action(2,"Prioriser les héros",str(len(priorities))+" écarts de niveaux observés dans les relevés récents.","sa-heroes")
    if categories["inactive"]: action(2,"Examiner les progressions stagnantes","Vérifier les objectifs, les héros MAX et les absences avant toute décision.","sa-members")
    if categories["promotion"] or categories["progress"]:
        strengths.append("Des membres répondent aux critères de promotion ou de progression remarquable.")
        action(3,"Valoriser les performances","Examiner les candidatures et les progressions remarquables.","sa-members")
    actions.sort(key=lambda x:x["priority"])
    health="Données insuffisantes"
    if member_count and participation is not None and coverage is not None and coverage>=80 and not errors and "disponibilités" in loaded:
        health="À renforcer" if participation<85 else "À surveiller" if participation<95 or confirmed_slots<size else "Favorable"
    report=dict(health=health,members=member_count,participation=participation,quality=quality,coverage=coverage,recent=recent_count,proposed=proposed,confirmed=confirmed_slots,missed=missed_total,overlap=missed_overlap,war_members=len(wars),strengths=strengths,weaknesses=weaknesses,actions=actions)
    return page("""<div class="hero"><div class="eyebrow">V18.3 · ASSISTANT STRATÉGIQUE</div><h2>Assistant stratégique des chefs</h2><p>Recommandations consultatives · archives des 30 derniers jours</p></div>{% for e in errors %}<p class="warn">{{e}}</p>{% endfor %}<style>.sa-report{border:1px solid #caa25466;border-radius:12px;padding:16px;background:#3a475b}.sa-action{border-left:3px solid #caa254;padding:10px;margin:8px 0;background:#3a475b}.sa-action[data-priority="1"]{border-color:#e07878}.sa-action[data-priority="2"]{border-color:#f1cd88}.sa-action[data-priority="3"]{border-color:#a8cdf2}.sa-report a{color:#f5c96d}</style><section class="sa-report" id="sa-coverage"><h2>Rapport stratégique global</h2><p>État observé : <b>{{report.health}}</b> · {{report.members}} membres actuels · {{report.war_members}} membres avec guerres archivées.</p><div class="cards">{% for label,value in [("Participation",report.participation),("Étoiles / attaque",report.quality),("Couverture des relevés",report.coverage)] %}<div class="stat">{{label}}<h2>{{"%.1f"|format(value) if value is not none else "—"}}{% if value is not none and label!="Étoiles / attaque" %} %{% endif %}</h2></div>{% endfor %}<div class="stat">CWL · places proposées<h2>{{report.proposed}} / {{size}}</h2></div><div class="stat">CWL · places confirmées<h2>{{report.confirmed}} / {{size}}</h2></div><div class="stat">Attaques manquées<h2>{{report.missed if report.missed is not none else "—"}}</h2></div></div><p>{{report.recent}} membres avec relevé récent. Absences chevauchant des guerres : {{report.overlap if report.overlap is not none else "—"}} attaques manquées concernées.</p><p>État indicatif : données insuffisantes si source en erreur, participation inconnue ou couverture des relevés sous 80 %. Sinon à renforcer sous 85 % de participation, à surveiller sous 95 % ou si la CWL manque de disponibilités confirmées, favorable dans les autres cas. Ce n'est pas une note globale de la valeur des joueurs.</p><h3>Forces observées</h3>{% for item in report.strengths %}<p>✓ {{item}}</p>{% else %}<p>Aucune force répondant aux seuils dans les données disponibles.</p>{% endfor %}<h3>Points à renforcer</h3>{% for item in report.weaknesses %}<p>• {{item}}</p>{% else %}<p>Aucun point identifié selon les critères disponibles ; cela ne garantit pas l'absence de problème.</p>{% endfor %}<h3>Plan d'action recommandé</h3>{% for item in report.actions %}<article class="sa-action" data-priority="{{item.priority}}"><small>{{ {1:"Prioritaire",2:"À examiner",3:"Valorisation"}[item.priority] }}</small><h4><a href="#{{item.target}}">{{item.title}}</a></h4><p>{{item.detail}}</p></article>{% else %}<p>Aucune action déclenchée par les règles actuelles.</p>{% endfor %}<small>Rapport recalculé à la consultation, sur les archives disponibles des 30 derniers jours. Les recommandations ne modifient aucune donnée.</small></section><div id="sa-members" class="cards">{% for key,label in labels %}<div class="stat">{{label}}<h2>{{categories[key]|map(attribute="tag")|unique|list|length}}</h2></div>{% endfor %}</div>{% for key,label in labels %}<section><h2>{{label}}</h2>{% for p in categories[key] %}<article style="border-left:3px solid #caa254;padding:10px;margin:8px 0;background:#3a475b;border-radius:6px"><a href="/player/{{p.tag}}"><b>{{p.name}}</b></a><p>{{p.reason}}</p></article>{% else %}<p>Aucun signal répondant aux critères dans les données disponibles.</p>{% endfor %}</section>{% endfor %}<section id="sa-cwl"><h2>Équipe CWL recommandée</h2><form method="get"><label>Début prévu <input type="date" name="start" value="{{start}}" required></label><label>Format <select name="size"><option value="15" {% if size==15 %}selected{% endif %}>15</option><option value="30" {% if size==30 %}selected{% endif %}>30</option></select></label><button>Calculer</button></form><p>Du {{start}} au {{end}} · {{eligible|length}} candidats évaluables · {{size}} places.</p><p>Score : 60 % participation, 40 % étoiles par attaque, minimum 3 guerres terminées sur 30 jours. Disponibilité confirmée prioritaire ; absence chevauchant la période exclue. Disponibilité non déclarée à confirmer. Aucun enregistrement automatique.</p><div style="overflow-x:auto"><table><thead><tr><th>Joueur</th><th>HDV</th><th>Score /100</th><th>Disponibilité</th><th>Suggestion</th></tr></thead><tbody>{% for p in candidates %}<tr><td><a href="/player/{{p.tag}}">{{p.name}}</a></td><td>{{p.hdv}}</td><td>{{"%.1f"|format(p.score) if p.score is not none else "—"}}</td><td>{{p.status}}</td><td>{{p.selection}}</td></tr>{% else %}<tr><td colspan="5">Aucun membre disponible dans les données.</td></tr>{% endfor %}</tbody></table></div></section><section id="sa-heroes"><h2>Priorités des héros</h2><p>Écarts aux plafonds HDV configurés, relevés de moins de trois jours. Les niveaux inconnus ne sont pas estimés.</p><div style="overflow-x:auto"><table><thead><tr><th>Joueur</th><th>Héros</th><th>Niveau</th><th>Manquants</th><th>Relevé</th></tr></thead><tbody>{% for p in priorities %}<tr><td><a href="/player/{{p.tag}}">{{p.name}}</a></td><td>{{p.hero|jeu_fr}}</td><td>{{p.level}} / {{p.limit}}</td><td>{{p.gap}}</td><td>{{p.day}}</td></tr>{% else %}<tr><td colspan="5">Aucune priorité calculable.</td></tr>{% endfor %}</tbody></table></div></section><section id="sa-missed"><h2>Attaques manquées · 30 jours</h2><p>Une absence déclarée chevauchant une guerre est un élément de contexte, pas une justification automatique. Les attaques manquées restent comptabilisées.</p><div style="overflow-x:auto"><table><thead><tr><th>Joueur</th><th>Mode</th><th>Fin UTC</th><th>Adversaire</th><th>Manquées</th><th>Disponibilité déclarée</th></tr></thead><tbody>{% for p in missed_rows %}<tr><td><a href="/player/{{p.tag}}">{{p.name}}</a></td><td>{{"CWL" if p.kind=="cwl" else "GDC"}}</td><td>{{p.day}}</td><td>{{p.opponent}}</td><td>{{p.count}}</td><td>{{p.status}}</td></tr>{% else %}<tr><td colspan="6">Aucune attaque manquée dans les données disponibles.</td></tr>{% endfor %}</tbody></table></div></section><section><h2>Règles de décision</h2><p>Promotion : membre ou aîné, 5 guerres terminées minimum, aucune attaque manquée, moyenne de 2,5 étoiles minimum, sans surveillance déclarée. Surveillance : signalement existant ou 2 attaques manquées. Progression remarquable : 20 niveaux observés minimum sur 30 jours. Progression stagnante : relevés récents couvrant au moins 12 jours dans la fenêtre de 14 jours, sans gain observé.</p><p>Les archives peuvent être incomplètes. Une stagnation ne signifie pas que le joueur est inactif. Les chefs restent seuls décisionnaires.</p></section>""",report=report,categories=categories,errors=errors,candidates=candidates,eligible=eligible,priorities=priorities,missed_rows=missed_rows,start=start,end=end,size=size,labels=[("promotion","Candidats à une promotion"),("watch","Joueurs à surveiller"),("inactive","Progression stagnante"),("progress","Progressions remarquables")])

def donation_archive_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS donation_observations (observed_at timestamptz NOT NULL, tag text NOT NULL, name text NOT NULL, donated integer NOT NULL, received integer NOT NULL, PRIMARY KEY(observed_at,tag))")

def archive_donations(data, observed_at):
    try:
        rows=[(observed_at,m["tag"],m.get("name",m["tag"]),m["donations"],m["donationsReceived"]) for m in data.get("memberList",[]) if m.get("tag") and isinstance(m.get("donations"),int) and isinstance(m.get("donationsReceived"),int)]
        if not rows: return
        with db() as conn:
            donation_archive_init(conn)
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO donation_observations VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",rows)
    except Exception: app.logger.warning("Donation archive unavailable")

@app.route("/championship",methods=["GET","POST"])
@auth
def championship():
    from datetime import date, timedelta
    month=request.args.get("month",datetime.now(timezone.utc).strftime("%Y-%m"))
    try:
        start=date.fromisoformat(month+"-01")
        end=date(start.year+(start.month==12),start.month%12+1,1)
        if start.day!=1: abort(400)
    except (ValueError,OverflowError): abort(400)
    errors=[]; players={}
    try:
        with db() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            records=conn.execute("SELECT kind,payload FROM war_archive WHERE month=%s AND payload->>'state'='warEnded' ORDER BY end_time",(month,)).fetchall()
        for kind,w in records:
            if w.get("clan",{}).get("tag")!=TAG: continue
            for m in w.get("clan",{}).get("members",[]):
                tag=m.get("tag")
                if not tag: continue
                p=players.setdefault(tag,dict(tag=tag,name=m.get("name",tag),wars=0,used=0,expected=0,stars=0,triples=0,full=0,damage=0))
                p["name"]=m.get("name",p["name"])
                attacks=m.get("attacks",[])
                expected=w.get("attacksPerMember",1 if kind=="cwl" else 2)
                p["wars"]+=1
                p["used"]+=len(attacks)
                p["expected"]+=expected
                p["full"]+=int(len(attacks)>=expected)
                p["stars"]+=sum(a.get("stars",0) for a in attacks)
                p["triples"]+=sum(a.get("stars")==3 for a in attacks)
                p["damage"]+=sum(a.get("destructionPercentage",0) for a in attacks)
    except Exception:
        errors.append("Archives de guerre indisponibles ou partielles.")
    rows=list(players.values())
    for p in rows:
        p["missed"]=max(0,p["expected"]-p["used"])
        p["points"]=max(0,3*p["stars"]+2*p["triples"]+p["full"]-3*p["missed"])
        p["average"]=p["stars"]/p["used"] if p["used"] else None
        p["reliability"]=100*p["full"]/p["wars"] if p["wars"] else None
        p["destruction"]=p["damage"]/p["used"] if p["used"] else None
    rows.sort(key=lambda p:(-p["points"],p["name"].casefold(),p["tag"]))
    awards=[]
    if not errors:
        for key,label,eligible in [
            ("average","Meilleur attaquant",[p for p in rows if p["used"]>=5]),
            ("reliability","Joueur le plus fiable",[p for p in rows if p["wars"]>=5]),
            ("triples","Maître des 3 étoiles",[p for p in rows if p["triples"]>0])]:
            if eligible:
                best=max(p[key] for p in eligible)
                awards.append(dict(label=label,winners=[dict(tag=p["tag"],name=p["name"]) for p in eligible if p[key]==best],names=[p["name"] for p in eligible if p[key]==best],value=best,key=key))
    donation_rows={}; progress_rows={}; extra_errors=[]
    if month==datetime.now(timezone.utc).strftime("%Y-%m"):
        clan,clan_error=api(clanpath())
        if clan_error: extra_errors.append("Compteurs de dons actuels indisponibles.")
    try:
        with db() as conn:
            donation_archive_init(conn)
            donations=conn.execute("SELECT tag,name,observed_at,donated FROM donation_observations WHERE observed_at >= %s AND observed_at < %s ORDER BY tag,observed_at",(datetime.combine(start,datetime.min.time(),tzinfo=timezone.utc),datetime.combine(end,datetime.min.time(),tzinfo=timezone.utc))).fetchall()
        for tag,name,when,value in donations:
            item=donation_rows.setdefault(tag,dict(tag=tag,name=name,value=0,previous=None,count=0))
            if item["previous"] is not None:
                item["value"]+=max(0,value-item["previous"])
            item.update(name=name,previous=value,count=item["count"]+1)
    except Exception: extra_errors.append("Historique des dons indisponible.")
    try:
        with db() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            levels=conn.execute("SELECT tag,name,day,levels FROM player_daily WHERE day >= %s AND day < %s ORDER BY tag,day",(start,end)).fetchall()
        for tag,name,day,values in levels:
            if not isinstance(values,dict): continue
            item=progress_rows.setdefault(tag,dict(tag=tag,name=name,value=0,previous=None,count=0))
            prev=item["previous"]
            if prev is not None:
                item["value"]+=sum(max(0,v-prev[k]) for k,v in values.items() if k in prev and isinstance(v,int) and isinstance(prev[k],int))
            item.update(name=name,previous=values,count=item["count"]+1)
    except Exception: extra_errors.append("Historique de progression indisponible.")
    donation_rank=sorted([p for p in donation_rows.values() if p["count"]>=2],key=lambda p:(-p["value"],p["name"].casefold()))
    progress_rank=sorted([p for p in progress_rows.values() if p["count"]>=2],key=lambda p:(-p["value"],p["name"].casefold()))
    for label,key,items in [("Meilleur donateur","donations",donation_rank),("Meilleure progression","progress",progress_rank)]:
        if items and items[0]["value"]>0:
            best=items[0]["value"]
            awards.append(dict(label=label,key=key,value=best,winners=[dict(tag=p["tag"],name=p["name"]) for p in items if p["value"]==best],names=[p["name"] for p in items if p["value"]==best]))
    combined=[]
    if not errors and not extra_errors:
        dm={p["tag"]:p["value"] for p in donation_rank}
        pm={p["tag"]:p["value"] for p in progress_rank}
        qualified=[p for p in rows if p["used"]>=5 and p["tag"] in dm and p["tag"] in pm]
        max_w=max((p["points"] for p in qualified),default=0)
        max_d=max(dm.values(),default=0)
        max_p=max(pm.values(),default=0)
        if max_w and max_d and max_p:
            for p in qualified:
                score=round(50*p["points"]/max_w+25*dm[p["tag"]]/max_d+25*pm[p["tag"]]/max_p,2)
                combined.append(dict(name=p["name"],tag=p["tag"],score=score,donations=dm[p["tag"]],gains=pm[p["tag"]]))
            combined.sort(key=lambda p:(-p["score"],p["name"].casefold()))
            if combined:
                best=combined[0]["score"]
                awards.append(dict(label="Joueur du mois",key="overall",value=best,winners=[dict(tag=p["tag"],name=p["name"]) for p in combined if p["score"]==best],names=[p["name"] for p in combined if p["score"]==best]))
    rank=0; previous=None
    for i,p in enumerate(rows,1):
        if p["points"]!=previous: rank=i
        p["rank"]=rank
        previous=p["points"]
    from werkzeug.security import check_password_hash
    from psycopg.types.json import Jsonb
    current_month=datetime.now(timezone.utc).strftime("%Y-%m")
    admin=is_primary_admin()
    frozen=None; hall_error=None; annual=[]; history=[]; totals={}
    year=request.args.get("year",month[:4])
    if not re.fullmatch(r"[0-9]{4}",year): abort(400)
    try:
        with db() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS championship_final (month text PRIMARY KEY, payload jsonb NOT NULL, validated_at timestamptz NOT NULL DEFAULT now(), validator text NOT NULL)")
            if request.method=="POST":
                if not admin or not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
                code=request.form.get("admin_code","")
                configured=os.environ.get("ADMIN_HISTORY_HASH","")
                if not configured or len(code)>256 or not check_password_hash(configured,code):
                    time.sleep(2)
                    abort(403)
                if month>=current_month or errors or extra_errors or not awards or request.form.get("confirm")!="yes": abort(400)
                payload=dict(rows=rows,awards=awards,donation_rank=donation_rank,progress_rank=progress_rank,combined=combined,version="19.3")
                conn.execute("INSERT INTO championship_final(month,payload,validator) VALUES (%s,%s,%s) ON CONFLICT(month) DO NOTHING",(month,Jsonb(payload),session["username"]))
            saved=conn.execute("SELECT payload,validated_at,validator FROM championship_final WHERE month=%s",(month,)).fetchone()
            annual=conn.execute("SELECT month,payload,validated_at,validator FROM championship_final WHERE month LIKE %s ORDER BY month DESC",(year+"-%",)).fetchall()
            all_saved=conn.execute("SELECT month,payload FROM championship_final ORDER BY month DESC").fetchall()
        if saved:
            frozen=saved[1:]
            rows=saved[0]["rows"]; awards=saved[0]["awards"]; donation_rank=saved[0]["donation_rank"]; progress_rank=saved[0]["progress_rank"]; combined=saved[0]["combined"]
        for period,payload in all_saved:
            for award in payload.get("awards",[]):
                for winner in award.get("winners",[]):
                    tag=winner["tag"]
                    item=totals.setdefault(tag,dict(tag=tag,name=winner["name"],count=0))
                    item["count"]+=1
                    history.append(dict(month=period,tag=tag,name=winner["name"],label=award["label"]))
    except Exception as exc:
        from werkzeug.exceptions import HTTPException
        if isinstance(exc,HTTPException): raise
        hall_error="Panthéon indisponible : validation ou lecture non confirmée."
    if request.method=="POST" and not hall_error: return redirect("/championship?month="+month)
    leaders=sorted(totals.values(),key=lambda p:(-p["count"],p["name"].casefold(),p["tag"]))
    selected_tag=request.args.get("champion","")
    player_history=[h for h in history if not selected_tag or h["tag"]==selected_tag]
    podium=[p for p in rows if p["rank"]<=3]
    return page("""<div class="hero"><div class="eyebrow">V19.3 · CHAMPIONNAT DU CLAN</div><h2>Championnat mensuel Wars Team</h2><p>GDC et CWL · points et distinctions virtuelles</p></div><section><form method="get"><label>Mois <input type="month" name="month" value="{{month}}" required></label><button>Afficher</button></form><p>Classement {{'validé et figé' if frozen else 'provisoire'}} depuis les guerres terminées archivées. Les anciens membres ayant participé sont inclus.</p>{% for e in errors %}<p class="warn">{{e}}</p>{% endfor %}</section><style>.hof-podium{display:flex;flex-wrap:wrap;gap:12px;justify-content:center}.hof-medal{flex:1;min-width:140px;text-align:center;padding:20px;border:1px solid #caa254;border-radius:12px;background:#3a475b}.hof-medal[data-rank="2"]{border-color:#d8cfc0}.hof-medal[data-rank="3"]{border-color:#a18049}</style>{% if hall_error %}<p class="warn">{{hall_error}}</p>{% endif %}{% if frozen %}<p>Palmarès figé le {{frozen[0]}} par {{frozen[1]}}.</p>{% elif admin and not current and not errors and not extra_errors and awards and not hall_error %}<section><h2>Validation définitive</h2><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>Code administrateur<input type="password" name="admin_code" required maxlength="256"></label><label><input type="checkbox" name="confirm" value="yes" required> Je confirme les résultats observés, même si les archives sont incomplètes. Validation irréversible depuis le site.</label><button>Figer le palmarès</button></form></section>{% endif %}<section><h2>Podium du championnat</h2><div class="hof-podium">{% for p in podium %}<article class="hof-medal" data-rank="{{p.rank}}"><h2>{{ {1:"🥇",2:"🥈",3:"🥉"}[p.rank] }}</h2><b>{{p.name}}</b><p>{{p.points}} points · rang {{p.rank}}</p></article>{% else %}<p>Aucun podium calculable.</p>{% endfor %}</div></section><div class="cards">{% for a in awards %}<div class="stat"><small>★ {{a.label}}</small><h2>{{a.names|join(" · ")}}</h2><p>{{"%.2f"|format(a.value) if a.key=="average" else ("%.1f %%"|format(a.value) if a.key=="reliability" else a.value)}}</p></div>{% else %}<p>Aucune distinction calculable avec les données disponibles.</p>{% endfor %}</div><section><h2>Classement par points</h2><div style="overflow-x:auto"><table><thead><tr><th>Rang</th><th>Joueur</th><th>Points</th><th>Guerres</th><th>Attaques</th><th>Étoiles</th><th>Triples</th><th>Manquées</th><th>Fiabilité</th></tr></thead><tbody>{% for p in rows %}<tr><td>{{p.rank}}</td><td>{{p.name}}</td><td><b>{{p.points}}</b></td><td>{{p.wars}}</td><td>{{p.used}} / {{p.expected}}</td><td>{{p.stars}}</td><td>{{p.triples}}</td><td>{{p.missed}}</td><td>{{"%.1f %%"|format(p.reliability) if p.reliability is not none else "—"}}</td></tr>{% else %}<tr><td colspan="9">Aucune guerre terminée archivée pour ce mois.</td></tr>{% endfor %}</tbody></table></div></section><section><h2>Dons et progression observés</h2>{% for e in extra_errors %}<p class="warn">{{e}}</p>{% endfor %}{% for label,items in [("Dons observés",donation_rank),("Niveaux gagnés",progress_rank)] %}<h3>{{label}}</h3><table><thead><tr><th>Joueur</th><th>Points observés</th><th>Relevés</th></tr></thead><tbody>{% for p in items %}<tr><td>{{p.name}}</td><td>{{p.value}}</td><td>{{p.count}}</td></tr>{% else %}<tr><td colspan="3">Au moins deux relevés nécessaires.</td></tr>{% endfor %}</tbody></table>{% endfor %}<p>Dons : somme des hausses entre relevés du mois, hors premier compteur et baisses. Les remises à zéro et périodes non observées peuvent sous-estimer les dons. Progression : écarts positifs des niveaux déjà connus entre relevés du mois.</p><h3>Joueur du mois · classement combiné</h3><table><thead><tr><th>Joueur</th><th>Score /100</th><th>Dons observés</th><th>Niveaux gagnés</th></tr></thead><tbody>{% for p in combined %}<tr><td>{{p.name}}</td><td>{{p.score}}</td><td>{{p.donations}}</td><td>{{p.gains}}</td></tr>{% else %}<tr><td colspan="4">Données insuffisantes pour le classement combiné.</td></tr>{% endfor %}</tbody></table><p>50 % points de guerre, 25 % dons, 25 % progression, normalisés par les meilleurs résultats observés de chaque catégorie. Minimum cinq attaques et deux relevés dans chaque historique. Classement provisoire.</p></section><section><h2>🏆 Hall of Fame</h2><h3>Joueurs les plus titrés · tous les mois validés</h3><table><thead><tr><th>Joueur</th><th>Titres</th></tr></thead><tbody>{% for p in leaders %}<tr><td>{{p.name}} · {{p.tag}}</td><td>{{p.count}}</td></tr>{% else %}<tr><td colspan="2">Aucun palmarès validé.</td></tr>{% endfor %}</tbody></table><form method="get"><input type="hidden" name="month" value="{{month}}"><label>Année <input name="year" value="{{year}}" pattern="[0-9]{4}" required></label><label>Historique individuel<select name="champion"><option value="">Tous</option>{% for p in leaders %}<option value="{{p.tag}}" {% if selected_tag==p.tag %}selected{% endif %}>{{p.name}} · {{p.tag}}</option>{% endfor %}</select></label><button>Afficher</button></form><h3>Palmarès annuel · {{year}}</h3>{% for period,payload,when,validator in annual %}<details><summary>{{period}} · {{payload.awards|length}} distinctions</summary>{% for award in payload.awards %}<p>🏅 {{award.label}} : {{award.names|join(" · ")}}</p>{% endfor %}</details>{% else %}<p>Aucun mois validé pour cette année.</p>{% endfor %}<h3>Historique des titres</h3>{% for h in player_history %}<p>{{h.month}} · {{h.name}} · {{h.label}}</p>{% else %}<p>Aucun titre enregistré.</p>{% endfor %}</section><section><h2>Barème du championnat</h2><p>3 points par étoile, 2 points supplémentaires par triple, 1 point par guerre sans attaque manquée, moins 3 points par attaque manquée. Total minimum : zéro. Les égalités partagent le même rang.</p><p>Meilleur attaquant : moyenne d'étoiles sur au moins 5 attaques. Fiabilité : proportion de guerres complètes sur au moins 5 guerres. Maître des triples : nombre de triples. Les ex aequo partagent les distinctions. Les archives peuvent être incomplètes.</p></section>""",month=month,current=month==datetime.now(timezone.utc).strftime("%Y-%m"),rows=rows,awards=awards,errors=errors,extra_errors=extra_errors,donation_rank=donation_rank,progress_rank=progress_rank,combined=combined,frozen=frozen,admin=admin,hall_error=hall_error,annual=annual,year=year,leaders=leaders,selected_tag=selected_tag,player_history=player_history,podium=podium)

def normal_war_coverage(war, result, now):
    """Qualité du relevé des attaques de Wars Team, indépendamment de l'adversaire."""
    if war.get("state")=="warEnded":
        return "complet"
    if war.get("state")!="inWar":
        return None
    try:
        end=datetime.strptime(war["endTime"],"%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc)
    except (KeyError,TypeError,ValueError):
        return None
    if end>now:
        return None
    side=war.get("clan",{})
    members=side.get("members",[])
    final_count=(result or {}).get("clan",{}).get("attacks")
    observed=sum(len(m.get("attacks",[])) for m in members)
    if members and len(members)==war.get("teamSize") and type(final_count) is int and observed==final_count==side.get("attacks"):
        return "complet"
    return "partiel"

@app.route("/rankings")
@auth
def rankings():
    from datetime import date
    month=request.args.get("month",datetime.now(timezone.utc).strftime("%Y-%m"))
    try:
        start=date.fromisoformat(month+"-01")
        end=date(start.year+(start.month==12),start.month%12+1,1)
    except (ValueError,OverflowError):
        abort(400)
    errors=[]
    clan,e=api(clanpath())
    if e: errors.append(e)
    members={m["tag"]:m for m in clan.get("memberList",[])}
    current_war,war_error=api(clanpath("/currentwar"))
    if not war_error and current_war.get("state") in ("inWar","warEnded"):
        observe_war(current_war,"war")
    log,log_error=api(clanpath("/warlog?limit=50"))
    if log_error:
        errors.append("Journal des GDC indisponible. Les relevés individuels archivés restent pris en compte.")
    results={(w["endTime"],w["opponent"]["tag"]):w for w in log.get("items",[])
             if w.get("result") in ("win","lose","tie") and w.get("clan",{}).get("tag")==TAG
             and w.get("endTime","").startswith(month.replace("-","")) and w.get("opponent",{}).get("tag")
             and not w.get("isFriendlyWar") and w.get("warType") not in ("friendly","cwl")}
    coverage=[]
    now=datetime.now(timezone.utc)
    history={}
    records={}
    try:
        with db() as conn:
            progression_init(conn)
            archive_init(conn)
            for day,tag,name,levels in conn.execute("SELECT day,tag,name,levels FROM player_daily WHERE day<%s ORDER BY tag,day",(end,)).fetchall():
                history.setdefault(tag,[]).append((day,name,levels))
            for kind,payload in conn.execute("SELECT kind,payload FROM war_archive WHERE month=%s",(month,)).fetchall():
                records[(kind,payload.get("endTime"),payload.get("opponent",{}).get("tag"))]=payload
    except Exception: errors.append("Historique permanent indisponible ou incomplet.")
    wars={}
    for (kind,end_time,opponent),w in records.items():
        if kind=="war":
            quality=normal_war_coverage(w,results.pop((end_time,opponent),None),now)
            if not quality: continue
            coverage.append((end_time,w.get("opponent",{}).get("name",opponent),quality))
        else:
            results.pop((end_time,opponent),None)
            if w.get("state")!="warEnded": continue
            quality="complet"
        for m in w.get("clan",{}).get("members",[]):
            p=wars.setdefault(m["tag"],dict(name=m.get("name",""),used=0,expected=0,full=0,wars=0,partial=0,observed=0,stars=0,triples=0))
            attacks=m.get("attacks",[])
            expected=w.get("attacksPerMember",1 if kind=="cwl" else 2)
            p["observed"]+=len(attacks)
            if quality=="complet":
                p["used"]+=min(len(attacks),expected)
                p["expected"]+=expected
                p["full"]+=int(len(attacks)>=expected)
                p["wars"]+=1
            else:
                p["partial"]+=1
            p["stars"]+=sum(a.get("stars",0) for a in attacks)
            p["triples"]+=sum(a.get("stars")==3 for a in attacks)
    coverage.extend((end_time,w["opponent"].get("name",opp),"sans détail individuel") for (end_time,opp),w in results.items())
    coverage.sort(reverse=True)
    current=month==datetime.now(timezone.utc).strftime("%Y-%m")
    tags=set(members) if current and not e else set(wars)|{tag for tag,items in history.items() if any(d>=start for d,_,_ in items)}
    rows=[]
    hero_limits=custom_limits()
    for tag in tags:
        items=history.get(tag,[])
        w=wars.get(tag)
        m=members.get(tag,{})
        name=m.get("name") or (items[-1][1] if items else (w or {}).get("name",tag))
        gains=0
        for i in range(1,len(items)):
            day,_,levels=items[i]
            if day<start: continue
            prev=items[i-1][2]
            gains+=sum(max(0,v-prev[k]) for k,v in levels.items() if k in prev)
        latest=items[-1][2] if items and items[-1][0]>=start else {}
        limits=hero_limits.get(latest.get("HDV"))
        vals=[latest.get("heroes|home|"+n) for n in HERO_NAMES]
        development=100*sum(min(v,l) for v,l in zip(vals,limits) if l)/sum(limits) if limits and all(v is not None for v,l in zip(vals,limits) if l) else None
        participation=100*w["used"]/w["expected"] if w and w["expected"] else None
        reliability=100*w["full"]/w["wars"] if w and w["wars"] else None
        attack=100*w["stars"]/(3*w["observed"]) if w and w["observed"] else None
        score=0.30*development+0.25*participation+0.25*reliability+0.20*attack if all(v is not None for v in (development,participation,reliability,attack)) else None
        rows.append(dict(tag=tag,name=name,development=development,participation=participation,reliability=reliability,attack=attack,score=score,gains=gains,stars=w["stars"] if w else None,triples=w["triples"] if w else None,wars=w["wars"] if w else 0,partial=w["partial"] if w else 0))
    sort=request.args.get("sort","score")
    if sort not in ("score","development","participation","reliability","attack","gains","stars","triples"): sort="score"
    rows.sort(key=lambda p:(p[sort] is None,-(p[sort] or 0),p["name"].casefold()))
    awards=[]
    for key,label in [("score","Joueur du mois"),("gains","Meilleure progression"),("stars","Maître des étoiles"),("triples","Maître des 3 étoiles"),("development","Maître des héros"),("reliability","Pilier du clan")]:
        eligible=[p for p in rows if p[key] is not None and (key not in ("gains","stars","triples") or p[key]>0)]
        if eligible:
            best=max(p[key] for p in eligible)
            awards.append((label,sorted(p["name"] for p in eligible if abs(p[key]-best)<0.000001),best))
    return page("""<div class="hero"><div class="eyebrow">V12 · CLASSEMENTS ET RÉCOMPENSES</div><h2>Panthéon Wars Team</h2><p>Développement, performances et fiabilité</p></div><section><form method="get" class="filters"><label>Mois<input type="month" name="month" value="{{month}}" required></label><label>Classement<select name="sort">{% for k,l in [('score','Général'),('development','Développement'),('participation','Participation'),('reliability','Fiabilité'),('attack','Qualité des attaques'),('gains','Progression'),('stars','Étoiles'),('triples','3 étoiles')] %}<option value="{{k}}" {% if sort==k %}selected{% endif %}>{{l}}</option>{% endfor %}</select></label><button>Afficher</button></form>{% for e in errors %}<p class="warn">{{e}}</p>{% endfor %}<p>Résultats {{'provisoires' if current else 'recalculés depuis les archives'}}. Un score général nécessite les quatre composantes disponibles.</p></section>{% if coverage %}<details class="card"><summary>Guerres normales du mois · {{coverage|length}}</summary><p>Un relevé partiel crédite les attaques observées. La participation et la fiabilité utilisent uniquement les relevés complets.</p>{% for end,name,quality in coverage %}<p>{{end[6:8]}}/{{end[4:6]}} · {{name}} · {{quality}}</p>{% endfor %}</details>{% endif %}<div class="cards">{% for label,names,value in awards %}<div class="stat"><small>★ {{label}}</small><h2>{{names|join(' · ')}}</h2><p>{{'%.1f'|format(value)}}</p></div>{% else %}<p>Pas encore de données suffisantes pour attribuer des distinctions.</p>{% endfor %}</div><section><h2>Classement général et scores</h2><table><thead><tr><th>Rang</th><th>Joueur</th><th>Général /100</th><th>Développement</th><th>Participation</th><th>Fiabilité</th><th>Attaque</th><th>Progression</th><th>Guerres</th></tr></thead><tbody>{% for p in rows %}<tr><td>{{loop.index if p[sort] is not none else '—'}}</td><td>{{p.name}}</td>{% for key in ['score','development','participation','reliability','attack'] %}<td>{% if p[key] is not none %}{{'%.1f'|format(p[key])}}<div class="bar" style="width:{{p[key]}}%"></div>{% else %}—{% endif %}</td>{% endfor %}<td>+{{p.gains}}</td><td>{{p.wars}}{% if p.partial %} + {{p.partial}} partielle(s){% endif %}</td></tr>{% else %}<tr><td colspan="9">Aucune donnée disponible.</td></tr>{% endfor %}</tbody></table></section><section><h2>Calcul des scores</h2><p>30 % développement des héros, 25 % participation, 25 % fiabilité, 20 % étoiles par attaque. Développement calculé au dernier relevé du mois avec le barème HDV disponible. Participation : attaques utilisées / prévues. Fiabilité : guerres avec toutes les attaques utilisées / guerres terminées. Attaque : étoiles obtenues / maximum possible.</p><p>Les distinctions sont calculées automatiquement, les ex æquo sont conservés. Le mois courant utilise les membres actuels; les mois précédents utilisent les joueurs observés. Les archives incomplètes peuvent modifier les résultats.</p></section>""",month=month,sort=sort,rows=rows,awards=awards,coverage=coverage,errors=errors,current=current)

_admin_cache=(0,{})
_admin_lock=threading.Lock()
def admin_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS clan_settings(key text PRIMARY KEY,value jsonb NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS chief_audit(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,actor text NOT NULL,action text NOT NULL,target text NOT NULL,created_at timestamptz NOT NULL DEFAULT now())")
def audit_change(conn,action,target):
    admin_init(conn)
    conn.execute("INSERT INTO chief_audit(actor,action,target) VALUES (%s,%s,%s)",(session.get("username",""),action,target))
def settings_read():
    global _admin_cache
    with _admin_lock:
        if time.monotonic()-_admin_cache[0]<300: return _admin_cache[1]
        try:
            with db() as conn:
                admin_init(conn)
                values=dict(conn.execute("SELECT key,value FROM clan_settings").fetchall())
            _admin_cache=(time.monotonic(),values)
        except Exception:
            _admin_cache=(time.monotonic(),_admin_cache[1])
        return _admin_cache[1]
def custom_limits():
    limits=dict(HERO_LIMITS)
    for k,v in settings_read().get("hero_limits",{}).items():
        limits[int(k)]=v
    return limits

def notification_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS chief_notifications (key text PRIMARY KEY, category text NOT NULL, priority integer NOT NULL, message text NOT NULL, created_at timestamptz NOT NULL DEFAULT now())")
    conn.execute("CREATE TABLE IF NOT EXISTS chief_notification_state (chief text NOT NULL, key text NOT NULL REFERENCES chief_notifications(key), read_at timestamptz, archived boolean NOT NULL DEFAULT false, PRIMARY KEY(chief,key))")

def collect_notifications(conn):
    from datetime import timedelta
    import hashlib
    errors=[]
    def add(key,category,priority,message):
        key=hashlib.sha256(key.encode()).hexdigest()
        conn.execute("INSERT INTO chief_notifications(key,category,priority,message) VALUES (%s,%s,%s,%s) ON CONFLICT(key) DO NOTHING",(key,category,priority,message))
    for source in ("members","wars","notes","progress"):
        try:
            with conn.transaction():
                if source=="members":
                    for ident,name,event in conn.execute("SELECT id,name,event FROM member_events WHERE event IN ('arrival','departure') ORDER BY id DESC LIMIT 100").fetchall():
                        add("member:"+str(ident),"Membres",2 if event=="departure" else 1,name+" · "+("Arrivée" if event=="arrival" else "Départ"))
                elif source=="wars":
                    for kind,end,opp,payload in conn.execute("SELECT kind,end_time,opponent,payload FROM war_archive WHERE payload->>'state'='warEnded' ORDER BY end_time DESC LIMIT 30").fetchall():
                        for m in payload.get("clan",{}).get("members",[]):
                            missed=max(0,payload.get("attacksPerMember",1 if kind=="cwl" else 2)-len(m.get("attacks",[])))
                            if missed and m.get("tag"):
                                add("war:"+kind+":"+end+":"+opp+":"+m["tag"],"CWL" if kind=="cwl" else "GDC",3 if kind=="cwl" else 2,m.get("name","")+" · "+str(missed)+" attaque(s) manquée(s) · "+end[:8])
                elif source=="notes":
                    for ident,revision,tag in conn.execute("SELECT id,revision,tag FROM chief_notes WHERE priority='urgent' AND NOT archived").fetchall():
                        add("note:"+str(ident)+":"+str(revision),"Commentaires",3,"Note urgente à consulter · "+tag)
                else:
                    today=datetime.now(timezone.utc).date()
                    rows=conn.execute("SELECT tag,day,name,levels FROM player_daily WHERE day >= %s ORDER BY tag,day",(today-timedelta(days=14),)).fetchall()
                    players={}
                    for tag,day,name,levels in rows:
                        if isinstance(levels,dict): players.setdefault(tag,[]).append((day,name,levels))
                    for tag,items in players.items():
                        if len(items)<2 or items[-1][0]<today-timedelta(days=2): continue
                        gain=sum(max(0,v-prev[k]) for (_,_,prev),(_,_,cur) in zip(items,items[1:]) for k,v in cur.items() if k in prev and isinstance(v,int) and isinstance(prev[k],int))
                        if gain>=20:
                            add("progress:"+tag+":"+today.strftime("%G-%V"),"Progression",1,items[-1][1]+" · "+str(gain)+" niveaux gagnés sur les relevés des 14 derniers jours")
        except Exception: errors.append(source)
    return errors

@app.post("/notifications/state")
@auth
def notification_state():
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    chief=session["username"].casefold()
    action=request.form.get("action","")
    key=request.form.get("key","")
    with db() as conn:
        notification_init(conn)
        if action=="read_all":
            conn.execute("INSERT INTO chief_notification_state(chief,key,read_at) SELECT %s,key,now() FROM chief_notifications ON CONFLICT(chief,key) DO UPDATE SET read_at=COALESCE(chief_notification_state.read_at,now())",(chief,))
        elif action in ("read","unread","archive","restore"):
            if not conn.execute("SELECT 1 FROM chief_notifications WHERE key=%s",(key,)).fetchone(): abort(404)
            conn.execute("INSERT INTO chief_notification_state(chief,key) VALUES (%s,%s) ON CONFLICT DO NOTHING",(chief,key))
            if action in ("read","unread"):
                conn.execute("UPDATE chief_notification_state SET read_at=CASE WHEN %s THEN now() ELSE NULL END WHERE chief=%s AND key=%s",(action=="read",chief,key))
            else:
                conn.execute("UPDATE chief_notification_state SET archived=%s WHERE chief=%s AND key=%s",(action=="archive",chief,key))
        else: abort(400)
    return redirect("/notifications")

@app.route("/notifications")
@auth
def notifications():
    notices=[]; error=""; unread=0
    chief=session["username"].casefold()
    try:
        with db() as conn:
            notification_init(conn)
            errors=collect_notifications(conn)
            if errors: error="Sources partiellement indisponibles : "+", ".join(errors)
            notices=conn.execute("SELECT n.key,n.category,n.priority,n.message,n.created_at AT TIME ZONE 'America/Toronto',s.read_at IS NOT NULL,COALESCE(s.archived,false) FROM chief_notifications n LEFT JOIN chief_notification_state s ON s.key=n.key AND s.chief=%s ORDER BY n.priority DESC,n.created_at DESC",(chief,)).fetchall()
            unread=sum(not r[5] and not r[6] for r in notices)
    except Exception: error="Notifications temporairement indisponibles."
    from flask import make_response
    response=make_response(page("""<div class="hero"><div class="eyebrow">V21.6 · NOTIFICATIONS</div><h2>Centre de notifications</h2><p>{{unread}} non lue(s) · {{session.username}}</p></div><p class="warn">{{error}}</p><section><form method="post" action="/notifications/state"><input type="hidden" name="csrf" value="{{session.csrf}}"><button name="action" value="read_all">Tout marquer comme lu</button></form><input id="notify-q" placeholder="Rechercher"><select id="notify-cat"><option value="">Toutes catégories</option>{% for cat in ["GDC","CWL","Membres","Commentaires","Progression"] %}<option>{{cat}}</option>{% endfor %}</select><select id="notify-state"><option value="active">Actives</option><option value="unread">Non lues</option><option value="archived">Archivées</option><option value="">Toutes</option></select>{% for key,cat,priority,message,when,read,archived in notices %}<article class="notify-item" data-priority="{{priority}}" data-cat="{{cat}}" data-read="{{'yes' if read else 'no'}}" data-arch="{{'yes' if archived else 'no'}}" style="background:#3a475b;border:1px solid #394457;border-radius:12px;padding:14px;margin:10px 0"><h3>{{cat}} · {{["","Information","Importante","Urgente"][priority]}} · {{"Lue" if read else "Non lue"}}</h3><p>{{message}}</p><small>Détectée le {{when}} (Québec)</small>{% if cat=="Commentaires" %}<p><a href="/comments">Consulter les notes</a></p>{% endif %}<form method="post" action="/notifications/state"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="key" value="{{key}}"><button name="action" value="{{'unread' if read else 'read'}}">{{"Marquer non lue" if read else "Marquer lue"}}</button><button name="action" value="{{'restore' if archived else 'archive'}}">{{"Restaurer" if archived else "Archiver"}}</button></form></article>{% else %}<p>Aucune notification observée.</p>{% endfor %}</section><script>(()=>{const q=document.getElementById("notify-q"),cat=document.getElementById("notify-cat"),state=document.getElementById("notify-state");function filter(){document.querySelectorAll(".notify-item").forEach(n=>{const a=n.dataset.arch==="yes",r=n.dataset.read==="yes";n.hidden=!(n.textContent.toLowerCase().includes(q.value.toLowerCase())&&(!cat.value||n.dataset.cat===cat.value)&&(!state.value||(state.value==="archived"?a:!a&&(state.value!=="unread"||!r))))})}for(const el of [q,cat,state])el.addEventListener("input",filter);filter()})();</script><small>Alertes internes détectées lors de la consultation. Aucun envoi externe.</small>""",notices=notices,error=error,unread=unread))
    response.headers["Cache-Control"]="no-store, private"
    return response

@app.route("/administration",methods=["GET","POST"])
@auth
def administration():
    global _admin_cache
    from werkzeug.security import check_password_hash
    from psycopg.types.json import Jsonb
    if not is_primary_admin(): abort(403)
    error=""
    unlocked=False
    audit=[];counts=[];identities=[];connections=[];diagnostics=[]
    if request.method=="POST":
        if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
        code=request.form.get("admin_code","")
        configured=os.environ.get("ADMIN_HISTORY_HASH","")
        if not configured or len(code)>256 or not check_password_hash(configured,code):
            time.sleep(2)
            error="Accès refusé."
        else:
            unlocked=True
            action=request.form.get("action","view")
            try:
                with db() as conn:
                    admin_init(conn)
                    if action=="settings":
                        title=request.form.get("title","Wars Team").strip()[:60]
                        if not title: abort(400)
                        conn.execute("INSERT INTO clan_settings VALUES ('title',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(Jsonb(title),))
                        audit_change(conn,"paramètres","titre")
                    elif action=="limits":
                        hdv=int(request.form.get("hdv","0"))
                        vals=[int(request.form.get("hero"+str(i),"-1")) for i in range(6)]
                        if not 1<=hdv<=30 or not all(0<=v<=300 for v in vals) or not sum(vals): abort(400)
                        conn.execute("SELECT pg_advisory_xact_lock(217313)")
                        old=conn.execute("SELECT value FROM clan_settings WHERE key='hero_limits'").fetchone()
                        limits=old[0] if old else {}
                        limits[str(hdv)]=vals
                        conn.execute("INSERT INTO clan_settings VALUES ('hero_limits',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(Jsonb(limits),))
                        audit_change(conn,"barème MAX",str(hdv))
                    elif action=="indexes":
                        database_indexes(conn)
                        audit_change(conn,"optimisation","index SQL")
                    elif action!="view": abort(400)
                    audit=conn.execute("SELECT actor,action,target,created_at AT TIME ZONE 'America/Toronto' FROM chief_audit ORDER BY id DESC LIMIT 300").fetchall()
                    tables=[r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename").fetchall()]
                    for source,query,target in [
                        ("Identifiants","SELECT display_name,last_login AT TIME ZONE 'America/Toronto',login_count FROM chef_identities ORDER BY last_login DESC LIMIT 300",identities),
                        ("Connexions","SELECT display_name,connected_at AT TIME ZONE 'America/Toronto' FROM chef_login_history ORDER BY connected_at DESC LIMIT 300",connections)]:
                        try:
                            with conn.transaction():
                                target.extend(conn.execute(query).fetchall())
                        except Exception:
                            diagnostics.append((source,"Indisponible"))
                    diagnostics.append(("Neon","Connexion réussie"))
                    diagnostics.append(("Stockage PostgreSQL",str(conn.execute("SELECT pg_database_size(current_database())").fetchone()[0])+" octets"))
                    diagnostics.append(("Quotas Neon / Render / GitHub","À vérifier dans les consoles fournisseurs ; aucun quota estimé"))
                    with _api_metrics_lock:
                        diagnostics.extend(system_metrics(dict(_api_metrics)))
                    diagnostics.append(("Collecte membres","Dernier succès il y a "+str(int(time.monotonic()-_roster_last))+" s" if _roster_last else "Aucun succès depuis démarrage"))
                    diagnostics.append(("Collecte progression","Dernier succès il y a "+str(int(time.monotonic()-_progress_last))+" s" if _progress_last else "Aucun succès depuis démarrage"))
                    for table in tables:
                        if conn.execute("SELECT to_regclass(%s)",(table,)).fetchone()[0]:
                            from psycopg import sql
                            counts.append((table,conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]))
                with _admin_lock: _admin_cache=(0,{})
                clan,api_error=api(clanpath())
                diagnostics.append(("Supercell","Données accessibles (cache possible)" if not api_error and clan.get("tag")==TAG else "Indisponible"))
                diagnostics.append(("Render","Application répond à cette requête"))
                diagnostics.append(("Cache","Durées : guerre 60 s, membres 300 s, profils 900 s"))
                diagnostics.append(("Collecte hors veille","Non garantie sur Render gratuit"))
                diagnostics.append(("Clé de session","Configurée" if os.environ.get("SECRET_KEY") else "Temporaire ou non configurée"))
            except Exception as exc:
                from werkzeug.exceptions import HTTPException
                if isinstance(exc,HTTPException): raise
                error="Opération indisponible ou paramètres invalides."
    response=app.make_response(page("""<div class="hero"><div class="eyebrow">V25.10 · CENTRE DE CONTRÔLE</div><h2>Paramètres et contrôle</h2></div><p class="warn">{{error}}</p><section><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>Code administrateur<input type="password" name="admin_code" required maxlength="256" autocomplete="off"></label><button name="action" value="view">Consulter</button></form></section>{% if unlocked %}<section><h2>Centre de surveillance technique</h2>{% for name,status in diagnostics %}<p>{{name}} · {{status}}</p>{% endfor %}<p>Mesures locales depuis le démarrage du processus, non représentatives des quotas fournisseurs. Les diagnostics ne révèlent aucune clé ni aucun mot de passe.</p><p><a href="https://console.neon.tech/" target="_blank" rel="noopener noreferrer">Neon</a> · <a href="https://dashboard.render.com/" target="_blank" rel="noopener noreferrer">Render</a> · <a href="https://github.com/dominiklaurin-boop/Wars-Team/actions" target="_blank" rel="noopener noreferrer">GitHub Actions</a></p></section><section><h2>Accès des chefs</h2><p>Identifiants déclaratifs : le mot de passe commun ne permet pas de vérifier leur identité.</p>{% for name,when,count in identities %}<p>{{name}} · {{when}} · {{count}} connexion(s)</p>{% endfor %}<h3>Dernières connexions</h3>{% for name,when in connections %}<p>{{when}} · {{name}}</p>{% endfor %}</section><section><h2>Personnalisation</h2><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>Titre du centre de commandement<input name="title" value="{{title}}" maxlength="60" required></label><label>Code administrateur<input type="password" name="admin_code" required maxlength="256"></label><button name="action" value="settings">Enregistrer</button></form></section><section><h2>Barèmes MAX</h2><table>{% for hdv,vals in limits|dictsort %}<tr><td>HDV {{hdv}}</td>{% for v in vals %}<td>{{v}}</td>{% endfor %}</tr>{% endfor %}</table><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>HDV<input type="number" name="hdv" min="1" max="30" required></label>{% for label in labels %}<label>{{label}}<input type="number" name="hero{{loop.index0}}" min="0" max="300" required></label>{% endfor %}<label>Code administrateur<input type="password" name="admin_code" required maxlength="256"></label><button name="action" value="limits">Enregistrer le barème</button></form></section><section><h2>Contrôle de la base</h2><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>Code administrateur<input type="password" name="admin_code" required maxlength="256"></label><button name="action" value="indexes">Créer les index non destructifs</button></form>{% for table,count in counts %}<p>{{table}} · {{count}} lignes</p>{% endfor %}<form method="post" action="/admin-backup"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>Code administrateur<input type="password" name="admin_code" required maxlength="256"></label><button>Télécharger la sauvegarde JSON</button></form></section><section><h2>Journal des modifications</h2>{% for actor,action,target,when in audit %}<p>{{when}} · {{actor}} · {{action}} · {{target}}</p>{% endfor %}<small>Identifiants déclaratifs, journal depuis V13.</small></section>{% endif %}""",error=error,unlocked=unlocked,audit=audit,counts=counts,identities=identities,connections=connections,diagnostics=diagnostics,title=settings_read().get("title","Wars Team") if unlocked else "",limits=custom_limits() if unlocked else {},labels=HERO_LABELS))
    response.headers["Cache-Control"]="no-store"
    return response

def team_init(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS cwl_teams(month text NOT NULL,size integer NOT NULL,payload jsonb NOT NULL,updated_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(month,size))")

@app.post("/cwl-team")
@auth
def save_cwl_team():
    from psycopg.types.json import Jsonb
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    month=request.form.get("month","")
    size=request.form.get("size","")
    kind=request.form.get("kind","all")
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])",month) or size not in ("15","30") or kind not in ("all","war","cwl"): abort(400)
    clan,e=api(clanpath())
    if e: return page("<p>Effectif indisponible. Réessayer.</p>"),503
    payload={m["tag"]:request.form.get(m["tag"],"Remplaçant") for m in clan.get("memberList",[])}
    if any(v not in ("Titulaire","Remplaçant","Indisponible") for v in payload.values()) or list(payload.values()).count("Titulaire")!=int(size):
        return page('<p>Le nombre de titulaires doit correspondre au format choisi.</p><a href="/war-intelligence?month={{month}}&size={{size}}&kind={{kind}}">Retour</a>',month=month,size=size,kind=kind),400
    with db() as conn:
        team_init(conn)
        conn.execute("INSERT INTO cwl_teams(month,size,payload) VALUES (%s,%s,%s) ON CONFLICT(month,size) DO UPDATE SET payload=EXCLUDED.payload,updated_at=now()",(month,int(size),Jsonb(payload)))
        audit_change(conn,"équipe CWL",month+"/"+size)
    return redirect("/war-intelligence?month="+month+"&size="+size+"&kind="+kind)

@app.post("/admin-backup")
@auth
def admin_backup():
    import json
    from werkzeug.security import check_password_hash
    from psycopg import sql
    if not is_primary_admin() or not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    code=request.form.get("admin_code","")
    configured=os.environ.get("ADMIN_HISTORY_HASH","")
    if not configured or len(code)>256 or not check_password_hash(configured,code):
        time.sleep(2)
        abort(403)
    tables={}
    with db() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for (name,) in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename").fetchall():
            tables[name]=[r[0] for r in conn.execute(sql.SQL("SELECT to_jsonb(t) FROM public.{} t").format(sql.Identifier(name))).fetchall()]
    stamp=datetime.now(timezone.utc).isoformat()
    payload=backup_manifest(tables,stamp)
    if not verify_backup_manifest(payload): abort(500)
    return Response(json.dumps(payload,ensure_ascii=False,default=str),mimetype="application/json",headers={"Content-Disposition":"attachment; filename=wars-team-backup-"+stamp[:10]+".json","Cache-Control":"no-store"})


def backup_manifest(tables,stamp):
    import json, hashlib
    canonical=lambda value: json.dumps(value,sort_keys=True,ensure_ascii=False,default=str,separators=(",",":"))
    integrity={name:{"rows":len(rows),"sha256":hashlib.sha256(canonical(sorted(canonical(row) for row in rows)).encode("utf-8")).hexdigest()} for name,rows in tables.items()}
    return {"format":"wars-team-data-v1","created_at":stamp,"tables":tables,"integrity":integrity}


def system_metrics(metrics):
    calls=metrics.get("calls",0)
    hits=metrics.get("hits",0)
    fetches=metrics.get("fetch_count",0)
    return [("Consultations API",str(calls)),("Appels réseau",str(metrics.get("network",0))),("Cache direct",f"{100*hits/calls:.1f} %" if calls else "Pas de mesure"),("Temps moyen traitement hors cache direct",f"{metrics.get('fetch_ms',0)/fetches:.1f} ms" if fetches else "Pas de mesure"),("Erreurs API observées",str(metrics.get("errors",0)))]

def verify_backup_manifest(payload):
    if not isinstance(payload,dict) or payload.get("format")!="wars-team-data-v1": return False
    tables=payload.get("tables")
    if not isinstance(tables,dict) or not all(isinstance(rows,list) for rows in tables.values()): return False
    return payload.get("integrity")==backup_manifest(tables,payload.get("created_at"))["integrity"]


# V26.1–3: additive recruitment and evaluation
def recruitment_tag(value):
    tag="#"+value.strip().upper().lstrip("#")
    return tag if re.fullmatch(r"#[0289PYLQGRJCUV]{3,15}",tag) else None

def recruitment_profile(p,limits):
    hdv=p.get("townHallLevel")
    cap=limits.get(hdv)
    levels={h.get("name"):h.get("level") for h in p.get("heroes",[]) if h.get("village")=="home"}
    development=None
    if cap and all(isinstance(levels.get(n),int) for n,v in zip(HERO_NAMES,cap) if v):
        development=round(100*sum(min(levels[n],v) for n,v in zip(HERO_NAMES,cap) if v)/sum(cap),1)
    return dict(tag=p.get("tag"),name=p.get("name"),hdv=hdv,xp=p.get("expLevel"),development=development)

def recruitment_init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS recruitment_candidates (
        tag text PRIMARY KEY,name text NOT NULL,status text NOT NULL,
        trial_start date,trial_end date,goal text NOT NULL DEFAULT '',
        updated_at timestamptz NOT NULL DEFAULT now())""")
    conn.execute("""CREATE TABLE IF NOT EXISTS recruitment_events (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,tag text NOT NULL,
        actor text NOT NULL,status text NOT NULL,trial_start date,trial_end date,
        goal text NOT NULL,created_at timestamptz NOT NULL DEFAULT now())""")

@app.route("/recruitment",methods=["GET","POST"])
@auth
def recruitment():
    from datetime import date
    tag=recruitment_tag(request.values.get("tag",""))
    profile=None;error="";rows=[];events=[]
    if request.values.get("tag") and not tag: error="Tag invalide."
    if request.method=="POST":
        if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
        status=request.form.get("status","")
        if not tag or status not in ("Candidat","En essai","Accepté","Refusé"): abort(400)
        try:
            start=date.fromisoformat(request.form["start"]) if request.form.get("start") else None
            end=date.fromisoformat(request.form["end"]) if request.form.get("end") else None
            if bool(start)!=bool(end) or (start and end<start) or (status=="En essai" and not start): abort(400)
        except ValueError: abort(400)
        goal=request.form.get("goal","").strip()[:500]
        p,e=api("/players/"+quote(tag,safe=""))
        if e or p.get("tag")!=tag: return page("<p>Profil indisponible. Aucun changement enregistré.</p>"),503
        try:
            with db() as conn:
                recruitment_init(conn)
                conn.execute("""INSERT INTO recruitment_candidates(tag,name,status,trial_start,trial_end,goal)
                    VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(tag) DO UPDATE SET
                    name=EXCLUDED.name,status=EXCLUDED.status,trial_start=EXCLUDED.trial_start,
                    trial_end=EXCLUDED.trial_end,goal=EXCLUDED.goal,updated_at=now()""",(tag,p["name"],status,start,end,goal))
                conn.execute("INSERT INTO recruitment_events(tag,actor,status,trial_start,trial_end,goal) VALUES (%s,%s,%s,%s,%s,%s)",(tag,session["username"],status,start,end,goal))
                audit_change(conn,"recrutement",tag)
            return redirect("/recruitment?tag="+quote(tag,safe=""))
        except Exception: error="Enregistrement indisponible."
    if tag:
        p,e=api("/players/"+quote(tag,safe=""))
        if not e and p.get("tag")==tag: profile=recruitment_profile(p,custom_limits())
        else: error=e or "Profil indisponible."
    try:
        with db() as conn:
            recruitment_init(conn)
            rows=conn.execute("SELECT tag,name,status,trial_start,trial_end,goal FROM recruitment_candidates ORDER BY updated_at DESC").fetchall()
            if tag: events=conn.execute("SELECT actor,status,trial_start,trial_end,goal,created_at FROM recruitment_events WHERE tag=%s ORDER BY id DESC LIMIT 100",(tag,)).fetchall()
    except Exception: error="Historique de recrutement indisponible."
    selected=next((r for r in rows if r[0]==tag),None)
    return page("""<div class="hero"><div class="eyebrow">V26.1–2 · DIRECTION DU CLAN</div><h2>Recrutement et périodes d’essai</h2></div><p class="warn">{{error}}</p>
    <section><form method="get"><label>Tag du candidat<input name="tag" value="{{tag or ''}}" required maxlength="16"></label><button>Analyser le profil</button></form></section>
    {% if profile %}<section><h2>{{profile.name}} · {{profile.tag}}</h2><div class="cards"><div class="stat">HDV <h2>{{profile.hdv}}</h2></div><div class="stat">XP <h2>{{profile.xp}}</h2></div><div class="stat">Développement héros <h2>{{profile.development if profile.development is not none else 'N/D'}}{% if profile.development is not none %}%{% endif %}</h2></div></div>
    <form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="tag" value="{{tag}}"><label>Décision <select name="status">{% for s in statuses %}<option {% if selected and selected[2]==s %}selected{% endif %}>{{s}}</option>{% endfor %}</select></label><label>Début essai<input type="date" name="start" value="{{selected[3] or '' if selected else ''}}"></label><label>Fin essai<input type="date" name="end" value="{{selected[4] or '' if selected else ''}}"></label><label>Objectifs et critères<textarea name="goal" maxlength="500">{{selected[5] if selected else ''}}</textarea></label><button>Enregistrer la décision</button></form></section>{% endif %}
    <section><h2>Candidatures enregistrées</h2><table><tr><th>Joueur</th><th>Statut</th><th>Essai</th><th>Objectifs</th></tr>{% for r in rows %}<tr><td><a href="/recruitment?tag={{r[0]|urlencode}}">{{r[1]}}</a></td><td>{{r[2]}}{% if r[2]=='En essai' and r[4] and r[4]<today %} · échéance dépassée{% endif %}</td><td>{{r[3] or '—'}} / {{r[4] or '—'}}</td><td>{{r[5]}}</td></tr>{% endfor %}</table></section>
    {% if events %}<section><h2>Historique du candidat</h2>{% for e in events %}<p>{{e[5]}} · {{e[0]}} · {{e[1]}} · {{e[2] or '—'}} / {{e[3] or '—'}} · {{e[4]}}</p>{% endfor %}</section>{% endif %}""",tag=tag,profile=profile,error=error,rows=rows,events=events,selected=selected,statuses=["Candidat","En essai","Accepté","Refusé"],today=date.today())

def leadership_evaluation(wars):
    result={}
    for kind,w in wars:
        if w.get("state")!="warEnded" or w.get("clan",{}).get("tag")!=TAG: continue
        expected=w.get("attacksPerMember",1 if kind=="cwl" else 2)
        if not isinstance(expected,int) or expected<1: continue
        for m in w["clan"].get("members",[]):
            attacks=m.get("attacks",[])[:expected]
            r=result.setdefault(m["tag"],dict(wars=0,expected=0,used=0,stars=0,full=0))
            r["wars"]+=1;r["full"]+=int(len(attacks)==expected);r["expected"]+=expected;r["used"]+=len(attacks);r["stars"]+=sum(a.get("stars",0) for a in attacks)
    for r in result.values():
        r["participation"]=round(100*r["used"]/r["expected"],1)
        r["average"]=round(r["stars"]/r["used"],2) if r["used"] else None
        r["score"]=round(0.6*r["participation"]+0.4*100*r["average"]/3,1) if r["wars"]>=3 and r["average"] is not None else None
    return result

@app.get("/member-evaluation")
@auth
def member_evaluation():
    from datetime import timedelta
    clan,error=api(clanpath())
    rows=[];stats={};warning=""
    try:
        with db() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout='8s'")
            cutoff=(datetime.now(timezone.utc)-timedelta(days=30)).strftime("%Y%m%dT%H%M%S")
            stats=leadership_evaluation(conn.execute("SELECT kind,payload FROM war_archive WHERE end_time >= %s AND payload->>'state'='warEnded'",(cutoff,)).fetchall())
    except Exception: warning="Archives indisponibles ou incomplètes."
    for m in clan.get("memberList",[]):
        rows.append((m,stats.get(m["tag"],{})))
    rows.sort(key=lambda r:(r[1].get("score") is not None,r[1].get("score") or 0),reverse=True)
    return page("""<div class="hero"><div class="eyebrow">V26.3 · DIRECTION DU CLAN</div><h2>Évaluation des membres</h2></div><p class="warn">{{error or ''}} {{warning}}</p><section><h2>Performance guerrière · 30 derniers jours</h2><p>Score indicatif : 60 % participation, 40 % étoiles moyennes. Minimum trois guerres terminées archivées et une attaque. Les données manquantes ne valent pas zéro.</p><table><tr><th>Membre</th><th>HDV</th><th>Guerres</th><th>Participation</th><th>Étoiles / attaque</th><th>Score /100</th></tr>{% for m,r in rows %}<tr><td>{{m.name}}</td><td>{{m.townHallLevel}}</td><td>{{r.get('wars','N/D')}}</td><td>{{r.participation ~ '%' if r else 'N/D'}}</td><td>{{r.average if r and r.average is not none else 'N/D'}}</td><td>{{r.score if r and r.score is not none else 'N/D'}}</td></tr>{% endfor %}</table><p>Évaluation consultative, limitée aux guerres archivées. Aucune sanction ni promotion automatique.</p></section>""",rows=rows,error=error,warning=warning)


# V26.4–6
def leadership_init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS leadership_objectives(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,tag text NOT NULL,goal text NOT NULL,due date NOT NULL,done boolean NOT NULL DEFAULT false,actor text NOT NULL,created_at timestamptz DEFAULT now())""")
    conn.execute("""CREATE TABLE IF NOT EXISTS leadership_discipline(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,tag text NOT NULL,note text NOT NULL,actor text NOT NULL,resolved boolean NOT NULL DEFAULT false,created_at timestamptz DEFAULT now())""")

def leadership_global(r,gains,dons):
    if r.get("score") is None or gains is None or dons is None: return None
    return round(.30*r["participation"]+.25*100*r["average"]/3+.20*100*r["full"]/r["wars"]+.15*min(100,gains*2)+.10*min(100,dons/10),1)

@app.route("/leadership-objectives",methods=["GET","POST"])
@auth
def leadership_objectives():
    from datetime import date,timedelta
    clan,error=api(clanpath())
    members={m["tag"]:m["name"] for m in clan.get("memberList",[])}
    rows=[];evaluations=[];warning=""
    if request.method=="POST" and not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    try:
        with db() as conn:
            leadership_init(conn)
            if request.method=="POST":
                if request.form.get("action")=="complete":
                    ident=int(request.form.get("id","0"))
                    conn.execute("UPDATE leadership_objectives SET done=true WHERE id=%s",(ident,))
                    audit_change(conn,"objectif terminé",str(ident))
                else:
                    tag=request.form.get("tag","")
                    goal=request.form.get("goal","").strip()
                    if (tag!="clan" and tag not in members) or not goal or len(goal)>500: abort(400)
                    due=date.fromisoformat(request.form.get("due",""))
                    conn.execute("INSERT INTO leadership_objectives(tag,goal,due,actor) VALUES (%s,%s,%s,%s)",(tag,goal,due,session["username"]))
                    audit_change(conn,"objectif créé",tag)
                return redirect("/leadership-objectives")
            rows=conn.execute("SELECT id,tag,goal,due,done,actor FROM leadership_objectives ORDER BY done,due,id").fetchall()
            cutoff=datetime.now(timezone.utc)-timedelta(days=30)
            wars=[];snapshots=[];donations=[]
            coverage=[True,True,True]
            for i,(sql,args) in enumerate([
                ("SELECT kind,payload FROM war_archive WHERE end_time >= %s AND payload->>'state'='warEnded'",(cutoff.strftime("%Y%m%dT%H%M%S"),)),
                ("SELECT day,tag,levels FROM player_daily WHERE day >= %s ORDER BY day",(cutoff.date(),)),
                ("SELECT observed_at,tag,donated,received FROM donation_observations WHERE observed_at >= %s ORDER BY observed_at",(cutoff,))]):
                try:
                    with conn.transaction():
                        data=conn.execute(sql,args).fetchall()
                    if i==0: wars=data
                    elif i==1: snapshots=data
                    else: donations=data
                except Exception: coverage[i]=False
            stats=leadership_evaluation(wars)
            for tag,name in members.items():
                totals,cov=report_totals([],snapshots,donations,tag)
                gains=totals["gains"] if cov["progression"] else None
                dons=totals["donated"] if cov["donations"] else None
                r=stats.get(tag,{})
                score=leadership_global(r,gains,dons)
                evaluations.append((name,r,gains,dons,score))
            evaluations.sort(key=lambda x:x[4] if x[4] is not None else -1,reverse=True)
            if not all(coverage): warning="Certaines archives sont indisponibles."
    except (ValueError,TypeError): abort(400)
    except Exception as exc:
        from werkzeug.exceptions import HTTPException
        if isinstance(exc,HTTPException): raise
        warning="Données indisponibles."
    return page("""<div class="hero"><h2>Objectifs et assistant de promotion</h2></div><p class="warn">{{error or ''}} {{warning}}</p><section><h2>Évaluation globale · 30 jours</h2><p>Participation 30 %, étoiles 25 %, guerres complètes 20 %, progression 15 % (50 niveaux = maximum), dons 10 % (1000 = maximum). Minimum trois guerres et observations de progression et dons. Suggestion consultative à partir de 85 points, sans promotion automatique.</p><table><tr><th>Joueur</th><th>Fiabilité</th><th>Niveaux</th><th>Dons observés</th><th>Score</th><th>Suggestion</th></tr>{% for n,r,g,d,s in evaluations %}<tr><td>{{n}}</td><td>{{(100*r.full/r.wars)|round(1) if r else 'N/D'}}{% if r %}%{% endif %}</td><td>{{g if g is not none else 'N/D'}}</td><td>{{d if d is not none else 'N/D'}}</td><td>{{s if s is not none else 'N/D'}}</td><td>{{'À examiner' if s is not none and s>=85 else '—'}}</td></tr>{% endfor %}</table></section><section><h2>Objectifs individuels et collectifs</h2><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><select name="tag"><option value="clan">Clan entier</option>{% for t,n in members.items() %}<option value="{{t}}">{{n}}</option>{% endfor %}</select><input name="goal" required maxlength="500" placeholder="Objectif"><input type="date" name="due" required><button>Créer</button></form>{% for id,t,g,d,done,a in rows %}<p>{{members.get(t,t)}} · {{g}} · {{d}} · {{a}} · {{'Atteint' if done else 'Échéance dépassée' if d<today else 'En cours'}}</p>{% if not done %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="complete"><input type="hidden" name="id" value="{{id}}"><button>Marquer atteint</button></form>{% endif %}{% endfor %}</section>""",members=members,rows=rows,evaluations=evaluations,error=error,warning=warning,today=date.today())

@app.route("/discipline",methods=["GET","POST"])
@auth
def discipline():
    from werkzeug.security import check_password_hash
    if not is_primary_admin(): abort(403)
    rows=[];members={};warning=""
    if request.method=="POST":
        if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
        secret=os.environ.get("ADMIN_HISTORY_HASH","")
        code=request.form.get("code","")
        if not secret or len(code)>256 or not check_password_hash(secret,code):
            time.sleep(2)
            abort(403)
        clan,error=api(clanpath())
        members={m["tag"]:m["name"] for m in clan.get("memberList",[])}
        with db() as conn:
            leadership_init(conn)
            action=request.form.get("action","view")
            if action=="add":
                tag=request.form.get("tag","");note=request.form.get("note","").strip()
                if tag not in members or not note or len(note)>500: abort(400)
                conn.execute("INSERT INTO leadership_discipline(tag,note,actor) VALUES (%s,%s,%s)",(tag,note,session["username"]))
                audit_change(conn,"avertissement",tag)
            elif action=="resolve":
                ident=request.form.get("id","")
                if not ident.isdigit(): abort(400)
                conn.execute("UPDATE leadership_discipline SET resolved=true WHERE id=%s",(int(ident),))
                audit_change(conn,"avertissement résolu",ident)
            elif action!="view": abort(400)
            rows=conn.execute("SELECT id,tag,note,actor,resolved,created_at FROM leadership_discipline ORDER BY id DESC LIMIT 500").fetchall()
    return page("""<div class="hero"><h2>Centre disciplinaire confidentiel</h2></div><section><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="password" name="code" required placeholder="Code administrateur"><button>Consulter</button></form></section>{% if request.method=='POST' %}<section><h2>Nouvel avertissement ou engagement</h2><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="add"><select name="tag">{% for t,n in members.items() %}<option value="{{t}}">{{n}}</option>{% endfor %}</select><textarea name="note" required maxlength="500"></textarea><input type="password" name="code" required><button>Enregistrer</button></form></section><section><h2>Historique</h2>{% for id,t,n,a,resolved,stamp in rows %}<p>{{members.get(t,t)}} · {{n}} · {{a}} · {{stamp}} · {{'Résolu' if resolved else 'Ouvert'}}</p>{% if not resolved %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="action" value="resolve"><input type="hidden" name="id" value="{{id}}"><input type="password" name="code" required><button>Résoudre</button></form>{% endif %}{% endfor %}</section>{% endif %}""",rows=rows,members=members)


# V26.7–10 Leadership command
def command_init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS leadership_command(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,kind text NOT NULL,title text NOT NULL,detail text NOT NULL,owner text NOT NULL,due date,priority text NOT NULL,status text NOT NULL DEFAULT 'open',actor text NOT NULL,created_at timestamptz DEFAULT now())""")
    conn.execute("""CREATE TABLE IF NOT EXISTS leadership_votes(item bigint REFERENCES leadership_command(id),voter text NOT NULL,vote text NOT NULL,PRIMARY KEY(item,voter))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS leadership_discussion(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,item bigint REFERENCES leadership_command(id),actor text NOT NULL,note text NOT NULL,created_at timestamptz DEFAULT now())""")

@app.route("/leadership-hq",methods=["GET","POST"])
@auth
def leadership_hq():
    from datetime import date
    if request.method=="POST" and not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    rows=[];votes=[];notes=[];calendar=[];counts={};warning=""
    try:
        with db() as conn:
            command_init(conn)
            if request.method=="POST":
                action=request.form.get("action","create")
                actor=session["username"]
                if action=="create":
                    kind=request.form.get("kind","")
                    title=request.form.get("title","").strip()
                    detail=request.form.get("detail","").strip()
                    owner=request.form.get("owner","").strip()
                    priority=request.form.get("priority","normal")
                    due=date.fromisoformat(request.form["due"]) if request.form.get("due") else None
                    if kind not in ("event","task","decision") or not title or len(title)>120 or len(detail)>1000 or len(owner)>40 or priority not in ("normal","high","urgent") or (kind=="event" and not due): abort(400)
                    conn.execute("INSERT INTO leadership_command(kind,title,detail,owner,due,priority,actor) VALUES (%s,%s,%s,%s,%s,%s,%s)",(kind,title,detail,owner,due,priority,actor))
                else:
                    ident=int(request.form.get("id","0"))
                    item=conn.execute("SELECT kind,status FROM leadership_command WHERE id=%s FOR UPDATE",(ident,)).fetchone()
                    if not item: abort(404)
                    if action=="close":
                        conn.execute("UPDATE leadership_command SET status='closed' WHERE id=%s",(ident,))
                    elif action=="vote":
                        vote=request.form.get("vote")
                        if item!=("decision","open") or vote not in ("yes","no","abstain"): abort(400)
                        conn.execute("INSERT INTO leadership_votes VALUES (%s,%s,%s) ON CONFLICT(item,voter) DO UPDATE SET vote=EXCLUDED.vote",(ident,actor.casefold(),vote))
                    elif action=="note":
                        note=request.form.get("note","").strip()
                        if not note or len(note)>500: abort(400)
                        conn.execute("INSERT INTO leadership_discussion(item,actor,note) VALUES (%s,%s,%s)",(ident,actor,note))
                    else: abort(400)
                audit_change(conn,"leadership "+action,str(request.form.get("id","new")))
                return redirect("/leadership-hq")
            rows=conn.execute("SELECT id,kind,title,detail,owner,due,priority,status,actor FROM leadership_command ORDER BY status DESC,due NULLS LAST,id DESC LIMIT 300").fetchall()
            votes=conn.execute("SELECT item,vote,count(*) FROM leadership_votes GROUP BY item,vote").fetchall()
            notes=conn.execute("SELECT item,actor,note,created_at FROM leadership_discussion ORDER BY id DESC LIMIT 300").fetchall()
            for label,sql in [
                ("Candidatures","SELECT count(*) FROM recruitment_candidates WHERE status='Candidat'"),
                ("Essais","SELECT count(*) FROM recruitment_candidates WHERE status='En essai'"),
                ("Objectifs","SELECT count(*) FROM leadership_objectives WHERE NOT done")]:
                try:
                    with conn.transaction(): counts[label]=conn.execute(sql).fetchone()[0]
                except Exception: counts[label]=None
            for sql in [
                "SELECT trial_end,name,'Fin essai' FROM recruitment_candidates WHERE status='En essai' AND trial_end IS NOT NULL",
                "SELECT due,goal,'Objectif' FROM leadership_objectives WHERE NOT done",
                "SELECT start_day,tag,'Début absence' FROM member_absences WHERE end_day>=current_date AND status='absent'",
                "SELECT due,title,kind FROM leadership_command WHERE due IS NOT NULL AND status='open'"]:
                try:
                    with conn.transaction(): calendar.extend(conn.execute(sql).fetchall())
                except Exception: warning="Calendrier partiellement disponible."
    except (ValueError,TypeError): abort(400)
    except Exception as exc:
        from werkzeug.exceptions import HTTPException
        if isinstance(exc,HTTPException): raise
        warning="Données indisponibles."
    calendar.extend(command_war_dates())
    calendar.sort(key=lambda x:x[0])
    return page("""<div class="hero"><h2>Quartier général des chefs</h2></div><p class="warn">{{warning}}</p><div class="cards">{% for n,v in counts.items() %}<div class="stat">{{n}}<h2>{{v if v is not none else 'N/D'}}</h2></div>{% endfor %}</div><section><h2>Calendrier des échéances</h2><p><a href="/war">Guerre actuelle</a> · <a href="/cwl">CWL</a> · <a href="/members">Absences</a></p>{% for d,n,k in calendar %}<p>{{d}} · {{k}} · {{n}}</p>{% endfor %}</section><section><h2>Créer un événement, une tâche ou une proposition</h2><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><select name="kind"><option value="event">Événement</option><option value="task">Tâche</option><option value="decision">Proposition</option></select><input name="title" required maxlength="120" placeholder="Titre"><textarea name="detail" maxlength="1000" placeholder="Détails"></textarea><input name="owner" maxlength="40" placeholder="Chef responsable"><input type="date" name="due"><select name="priority"><option value="normal">Normale</option><option value="high">Haute</option><option value="urgent">Urgente</option></select><button>Créer</button></form></section>{% for id,k,t,d,o,due,p,s,a in rows %}<section><h2>{{t}}</h2><p>{{k}} · {{p}} · {{s}} · {{o}} · {{due or '—'}} · {{a}}</p><p>{{d}}</p>{% if k=='decision' %}<p>Votes consultatifs (identités déclarées) : {% for i,v,n in votes if i==id %}{{v}} {{n}} · {% endfor %}</p>{% if s=='open' %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="id" value="{{id}}"><input type="hidden" name="action" value="vote"><select name="vote"><option value="yes">Pour</option><option value="no">Contre</option><option value="abstain">Abstention</option></select><button>Voter</button></form>{% endif %}{% endif %}{% for i,a,n,stamp in notes if i==id %}<p>{{stamp}} · {{a}} : {{n}}</p>{% endfor %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="id" value="{{id}}"><input type="hidden" name="action" value="note"><input name="note" required maxlength="500"><button>Ajouter une note</button></form>{% if s=='open' %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="id" value="{{id}}"><input type="hidden" name="action" value="close"><button>Clôturer</button></form>{% endif %}</section>{% endfor %}""",rows=rows,votes=votes,notes=notes,calendar=calendar,counts=counts,warning=warning)


# V26.11–20 War planner
def planner_init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS war_plans(war_key text NOT NULL,attacker text NOT NULL,slot integer NOT NULL,target text NOT NULL,note text NOT NULL,actor text NOT NULL,updated_at timestamptz DEFAULT now(),PRIMARY KEY(war_key,attacker,slot))""")
    conn.execute("ALTER TABLE war_plans DROP CONSTRAINT IF EXISTS war_plans_war_key_target_key")
    conn.execute("""CREATE TABLE IF NOT EXISTS war_plan_events(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,war_key text NOT NULL,attacker text NOT NULL,slot integer NOT NULL,target text NOT NULL,note text NOT NULL,actor text NOT NULL,action text NOT NULL,created_at timestamptz DEFAULT now())""")

def planner_key(w):
    if w.get("state") not in ("preparation","inWar","warEnded") or w.get("clan",{}).get("tag")!=TAG: return None
    end=w.get("endTime","");opp=w.get("opponent",{}).get("tag","")
    return end+"|"+opp if end and opp else None

def planner_actual(w):
    return {(m["tag"],i+1):a for m in w.get("clan",{}).get("members",[]) for i,a in enumerate(sorted(m.get("attacks",[]),key=lambda a:a.get("order",0)))}

@app.route("/war-planner",methods=["GET","POST"])
@auth
def war_planner():
    w,error=api(clanpath("/currentwar"))
    key=planner_key(w) if not error else None
    allies={m["tag"]:m for m in w.get("clan",{}).get("members",[])}
    enemies={m["tag"]:m for m in w.get("opponent",{}).get("members",[])}
    actual=planner_actual(w)
    per=w.get("attacksPerMember",2)
    plans=[];history=[];keys=[];warning=""
    chosen=request.args.get("history","")
    if request.method=="POST":
        if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
        if not key or w.get("state") not in ("preparation","inWar") or request.form.get("war_key")!=key: abort(409)
    try:
        with db() as conn:
            planner_init(conn)
            if request.method=="POST":
                attacker=request.form.get("attacker","");target=request.form.get("target","")
                slot=int(request.form.get("slot","0"));note=request.form.get("note","").strip()
                action=request.form.get("action","assign")
                if attacker not in allies or not 1<=slot<=per or (attacker,slot) in actual or len(note)>500: abort(400)
                conn.execute("SELECT pg_advisory_xact_lock(217326)")
                if action=="release":
                    old=conn.execute("DELETE FROM war_plans WHERE war_key=%s AND attacker=%s AND slot=%s RETURNING target,note",(key,attacker,slot)).fetchone()
                    if not old: abort(404)
                    target,note=old
                elif action=="assign":
                    if target not in enemies: abort(400)
                    if any((a,s) not in actual for a,s in conn.execute("SELECT attacker,slot FROM war_plans WHERE war_key=%s AND target=%s AND NOT (attacker=%s AND slot=%s)",(key,target,attacker,slot)).fetchall()): abort(409)
                    conn.execute("""INSERT INTO war_plans(war_key,attacker,slot,target,note,actor) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(war_key,attacker,slot) DO UPDATE SET target=EXCLUDED.target,note=EXCLUDED.note,actor=EXCLUDED.actor,updated_at=now()""",(key,attacker,slot,target,note,session["username"]))
                else: abort(400)
                conn.execute("INSERT INTO war_plan_events(war_key,attacker,slot,target,note,actor,action) VALUES (%s,%s,%s,%s,%s,%s,%s)",(key,attacker,slot,target,note,session["username"],action))
                audit_change(conn,"plan guerre "+action,attacker)
                return redirect("/war-planner")
            keys=[x[0] for x in conn.execute("SELECT DISTINCT war_key FROM war_plan_events ORDER BY war_key DESC LIMIT 100")]
            if key: plans=conn.execute("SELECT attacker,slot,target,note,actor FROM war_plans WHERE war_key=%s ORDER BY attacker,slot",(key,)).fetchall()
            if chosen in keys: history=conn.execute("SELECT attacker,slot,target,note,actor,action,created_at FROM war_plan_events WHERE war_key=%s ORDER BY id DESC LIMIT 500",(chosen,)).fetchall()
    except (ValueError,TypeError): abort(400)
    except Exception as exc:
        from werkzeug.exceptions import HTTPException
        if isinstance(exc,HTTPException): raise
        warning="Planification indisponible."
    if key and w.get("state") in ("inWar","warEnded"): observe_war(w,"war")
    own=w.get("clan",{});opp=w.get("opponent",{})
    remaining=max(0,len(allies)*per-len(actual))
    scenario=planner_scenario(w,remaining)
    profiles={}
    if key and request.args.get("profiles")=="1":
        with ThreadPoolExecutor(max_workers=5) as pool:
            for t,(p,e) in zip(enemies,pool.map(lambda t:api("/players/"+quote(t,safe="")),enemies)):
                if not e: profiles[t]=recruitment_profile(p,custom_limits())
    from zoneinfo import ZoneInfo
    from datetime import date
    try:
        composition_day=date.fromisoformat(request.args.get("jour",str(datetime.now(ZoneInfo("America/Toronto")).date())))
    except ValueError: abort(400)
    roster, roster_error=api(clanpath())
    availability={}
    recent={}
    composition_error=""
    try:
        with db() as conn:
            roster_init(conn)
            archive_init(conn)
            for tag,status in conn.execute("SELECT tag,status FROM member_absences WHERE start_day<=%s AND end_day>=%s",(composition_day,composition_day)):
                if status=="absent" or tag not in availability: availability[tag]=status
            for tag,used,capacity in conn.execute("""
                WITH appearances AS (
                    SELECT m->>'tag' AS tag, jsonb_array_length(coalesce(m->'attacks','[]')) AS used,
                           coalesce((payload->>'attacksPerMember')::int, CASE WHEN kind='cwl' THEN 1 ELSE 2 END) AS capacity,
                           row_number() OVER (PARTITION BY m->>'tag' ORDER BY end_time DESC,kind,opponent) AS n
                    FROM war_archive CROSS JOIN LATERAL jsonb_array_elements(payload->'clan'->'members') m
                    WHERE payload->>'state'='warEnded' AND payload->'clan'->>'tag'=%s)
                SELECT tag,used,capacity FROM appearances WHERE n<=5 ORDER BY tag,n""",(TAG,)):
                recent.setdefault(tag,[]).append((used,capacity))
    except Exception: composition_error="Disponibilités ou participations archivées indisponibles."
    return page("""<div class="hero"><h2>Centre de commandement des guerres</h2></div><details id="composition" data-owner="{{session.username}}" {% if request.args.get("selection") or request.args.get("jour") %}open{% endif %}><summary>Composer la prochaine guerre</summary><div id="pick-summary" role="status"></div>{% if request.args.get("selection") %}<a href="/#war-pick">Modifier ma sélection</a> · <a href="/war-planner?jour={{composition_day}}#composition">Voir tout le clan</a>{% endif %}<form method="get" action="#composition">{% if request.args.get("selection") %}<input type="hidden" name="selection" value="1">{% endif %}<label>Jour de la guerre <input type="date" name="jour" value="{{composition_day}}" required></label><button>Afficher</button></form>{% if composition_error or roster_error %}<p>{{composition_error or roster_error}}</p>{% endif %}<table><tr><th>Joueur</th><th>HDV</th><th>Disponibilité déclarée</th><th>5 dernières participations · attaques utilisées</th></tr>{% for m in roster.get("memberList",[]) %}<tr data-candidate="{{m.tag}}"><td>{{m.name}}</td><td>{{m.get("townHallLevel","—")}}</td><td>{{{"absent":"Absence déclarée","available":"Disponible","present":"Disponible"}.get(availability.get(m.tag),availability.get(m.tag,"Non renseignée"))}}</td><td>{% for used,capacity in recent.get(m.tag,[]) %}{{used}}/{{capacity}}{{" · " if not loop.last}}{% else %}Aucune participation documentée{% endfor %}{% if 0 < recent.get(m.tag,[])|length < 5 %} (historique partiel){% endif %}</td></tr>{% endfor %}</table></details><p class="warn">{{error or ''}} {{warning}}</p>{% if key %}<section><h2>{{own.name}} contre {{opp.name}}</h2><div class="cards"><div class="stat">Étoiles<h2>{{own.stars or 0}} – {{opp.stars or 0}}</h2></div><div class="stat">Attaques restantes<h2>{{remaining}}</h2></div></div><p>{{w.state|jeu_fr}} · {{w.endTime}}</p><h3>Adversaires et préparation</h3><p><a href="/war-planner?profiles=1">Charger les profils adverses</a></p><table><tr><th>Position</th><th>Adversaire</th><th>HDV</th><th>Meilleure attaque</th><th>Héros (profil actuel)</th></tr>{% for t,m in enemies.items()|sort(attribute='1.mapPosition') %}<tr><td>{{m.mapPosition}}</td><td>{{m.name}}</td><td>{{m.townhallLevel or m.townHallLevel}}</td><td>{{m.bestOpponentAttack.stars if m.bestOpponentAttack else '—'}}</td><td>{{profiles[t].development if t in profiles and profiles[t].development is not none else 'N/D'}}{% if t in profiles and profiles[t].development is not none %}%{% endif %}</td></tr>{% endfor %}</table></section>{% if w.state in ('preparation','inWar') %}<section><h2>Réserver ou attribuer une attaque</h2><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="war_key" value="{{key}}"><select name="attacker">{% for t,m in allies.items() %}<option value="{{t}}">{{m.name}}</option>{% endfor %}</select><select name="slot">{% for i in range(1,per+1) %}<option value="{{i}}">Attaque {{i}}</option>{% endfor %}</select><select name="target">{% for t,m in enemies.items() %}<option value="{{t}}">{{m.mapPosition}} · {{m.name}}</option>{% endfor %}</select><textarea name="note" maxlength="500" placeholder="Consignes stratégiques"></textarea><button>Attribuer</button></form></section>{% endif %}<section><h2>Plan et suivi réel</h2><table><tr><th>Attaquant</th><th>Attaque</th><th>Cible</th><th>Consignes</th><th>Résultat</th></tr>{% for a,s,t,n,actor in plans %}{% set hit=actual.get((a,s)) %}<tr><td>{{allies.get(a,{}).get('name',a)}}</td><td>{{s}}</td><td>{{enemies.get(t,{}).get('name',t)}}</td><td>{{n}} · {{actor}}</td><td>{% if hit %}{{'Conforme' if hit.defenderTag==t else 'Autre cible'}} · {{hit.stars}} ★{% elif w.state=='warEnded' %}Non réalisée{% else %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="war_key" value="{{key}}"><input type="hidden" name="attacker" value="{{a}}"><input type="hidden" name="slot" value="{{s}}"><input type="hidden" name="action" value="release"><button>Libérer</button></form>{% endif %}</td></tr>{% endfor %}</table></section><section><h2>Simulation d'étoiles</h2><p>Étoiles supplémentaires nécessaires pour dépasser le score adverse actuel : {{[0,(opp.stars or 0)-(own.stars or 0)+1]|max}}. Maximum théorique restant : {{[remaining*3,3*(w.teamSize or 0)-(own.stars or 0)]|min}}. Ne prédit pas les attaques adverses ni le départage par destruction.</p><table><tr><th>Étoiles adverses supplémentaires</th><th>Étoiles à gagner</th><th>Possible selon plafond</th></tr>{% for extra,need,possible in scenario %}<tr><td>{{extra}}</td><td>{{need}}</td><td>{{"Oui" if possible else "Non"}}</td></tr>{% endfor %}</table></section>{% endif %}<section><h2>Archives des stratégies</h2><form method="get"><select name="history">{% for k in keys %}<option {% if k==chosen %}selected{% endif %}>{{k}}</option>{% endfor %}</select><button>Consulter</button></form>{% for a,s,t,n,actor,action,stamp in history %}<p>{{stamp}} · {{actor}} · {{action}} · {{a}} / {{s}} → {{t}} · {{n}}</p>{% endfor %}</section>""",composition_day=composition_day,roster=roster,roster_error=roster_error,composition_error=composition_error,availability=availability,recent=recent,w=w,key=key,own=own,opp=opp,allies=allies,enemies=enemies,actual=actual,per=per,plans=plans,remaining=remaining,history=history,keys=keys,chosen=chosen,error=error,warning=warning,scenario=scenario,profiles=profiles)


def command_war_dates():
    from zoneinfo import ZoneInfo
    rows=[]
    def add(w,label):
        for field,caption in (("startTime","Début"),("endTime","Fin")):
            try:
                day=datetime.strptime(w[field],"%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc).astimezone(ZoneInfo("America/Toronto")).date()
                rows.append((day,label,caption))
            except (KeyError,ValueError,TypeError): pass
    w,e=api(clanpath("/currentwar"))
    if not e and planner_key(w): add(w,"Guerre classique")
    group,e=api(clanpath("/currentwar/leaguegroup"))
    if not e and group.get("season"):
        tags=list(dict.fromkeys(t for r in group.get("rounds",[])[-2:] for t in r.get("warTags",[]) if t!="#0"))
        with ThreadPoolExecutor(max_workers=4) as pool:
            for w,e in pool.map(lambda t:api("/clanwarleagues/wars/"+quote(t,safe="")),tags):
                if not e and TAG in (w.get("clan",{}).get("tag"),w.get("opponent",{}).get("tag")): add(w,"CWL "+group["season"])
    return rows

def planner_scenario(w,remaining):
    own=w.get("clan",{});opp=w.get("opponent",{})
    size=w.get("teamSize",0) or 0
    cap=max(0,min(remaining*3,size*3-own.get("stars",0)))
    used=sum(len(m.get("attacks",[])) for m in opp.get("members",[]))
    other=max(0,min((size*(w.get("attacksPerMember",2) or 2)-used)*3,size*3-opp.get("stars",0)))
    return [(x,max(0,opp.get("stars",0)+x-own.get("stars",0)+1),max(0,opp.get("stars",0)+x-own.get("stars",0)+1)<=cap) for x in sorted(set([0,other//2,other]))]


# V26.21–30 Gestion de la ligue
def cwl_master_init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS cwl_rotation(season text NOT NULL,day integer NOT NULL CHECK(day BETWEEN 1 AND 7),tag text NOT NULL,target text NOT NULL DEFAULT '',note text NOT NULL DEFAULT '',actor text NOT NULL,PRIMARY KEY(season,day,tag))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cwl_rotation_history(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,season text NOT NULL,day integer NOT NULL,payload jsonb NOT NULL,actor text NOT NULL,created_at timestamptz DEFAULT now())""")

def cwl_master_stats(matches):
    standings={}; own=[]; players={}
    for w in matches:
        if w.get("state")!="warEnded": continue
        a=w.get("clan",{});b=w.get("opponent",{})
        if not a.get("tag") or not b.get("tag"): continue
        for x,y in ((a,b),(b,a)):
            r=standings.setdefault(x["tag"],dict(name=x.get("name",x["tag"]),stars=0,damage=0,wins=0,wars=0))
            win=(x.get("stars",0),x.get("destructionPercentage",0))>(y.get("stars",0),y.get("destructionPercentage",0))
            r["stars"]+=x.get("stars",0)+10*int(win);r["damage"]+=x.get("destructionPercentage",0);r["wins"]+=int(win);r["wars"]+=1
            if x["tag"]==TAG:
                own.append(dict(w,clan=x,opponent=y))
    players=leadership_evaluation([("cwl",w) for w in own])
    return sorted(standings.values(),key=lambda r:(r["stars"],r["damage"]),reverse=True),players

@app.route("/cwl-master",methods=["GET","POST"])
@auth
def cwl_master():
    from psycopg.types.json import Jsonb
    season=request.args.get("season",datetime.now(timezone.utc).strftime("%Y-%m"))
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])",season): abort(400)
    size=30 if request.args.get("size")=="30" else 15
    day=request.args.get("day",1,type=int)
    if not 1<=day<=7: abort(400)
    clan,error=api(clanpath())
    members={m["tag"]:m for m in clan.get("memberList",[])}
    standings=[];players={};rotation={};seasons=[];records=[];team={};opponents=[];warning="";history=[];matches=[];eligible=set(members);registered=[];individual={};season_matches=[]
    if request.method=="POST" and not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    try:
        with db() as conn:
            cwl_master_init(conn);team_init(conn)
            row=conn.execute("SELECT payload FROM cwl_teams WHERE month=%s AND size=%s",(season,size)).fetchone()
            team=row[0] if row else {}
            group={}
            for sql in ["SELECT season FROM cwl_group_archive ORDER BY season DESC","SELECT payload FROM cwl_group_archive WHERE season=%s","SELECT payload FROM cwl_match_archive WHERE season=%s"]:
                try:
                    with conn.transaction():
                        data=conn.execute(sql,() if "WHERE" not in sql else (season,)).fetchall()
                    if "SELECT season" in sql: seasons=[r[0] for r in data]
                    elif "group_archive" in sql: group=data[0][0] if data else {}
                    else: matches=[r[0] for r in data]
                except Exception: warning="Archives CWL partielles."
            opponents=[x for x in group.get("clans",[]) if x.get("tag")!=TAG]
            registered=next((x.get("members",[]) for x in group.get("clans",[]) if x.get("tag")==TAG),[])
            eligible={m["tag"] for m in registered} if registered else set(members)
            members.update({m["tag"]:{**members.get(m["tag"],{}),**m} for m in registered})
            if request.method=="POST":
                if error: abort(503)
                selected=request.form.getlist("selected")
                if len(selected)!=size or len(set(selected))!=size or any(t not in eligible for t in selected): abort(400)
                payload={}
                for t in selected:
                    target=request.form.get("target_"+t,"").strip();note=request.form.get("note_"+t,"").strip()
                    if len(target)>80 or len(note)>300: abort(400)
                    payload[t]={"target":target,"note":note}
                targets=[p["target"].casefold() for p in payload.values() if p["target"]]
                if len(targets)!=len(set(targets)): abort(409)
                conn.execute("SELECT pg_advisory_xact_lock(217327)")
                conn.execute("DELETE FROM cwl_rotation WHERE season=%s AND day=%s",(season,day))
                for t,p in payload.items(): conn.execute("INSERT INTO cwl_rotation(season,day,tag,target,note,actor) VALUES (%s,%s,%s,%s,%s,%s)",(season,day,t,p["target"],p["note"],session["username"]))
                conn.execute("INSERT INTO cwl_rotation_history(season,day,payload,actor) VALUES (%s,%s,%s,%s)",(season,day,Jsonb(payload),session["username"]))
                audit_change(conn,"rotation CWL",season+"/"+str(day))
                return redirect("/cwl-master?season="+season+"&size="+str(size)+"&day="+str(day))
            rotation={t:(target,note) for t,target,note in conn.execute("SELECT tag,target,note FROM cwl_rotation WHERE season=%s AND day=%s",(season,day))}
            history=conn.execute("SELECT day,actor,created_at FROM cwl_rotation_history WHERE season=%s ORDER BY id DESC LIMIT 50",(season,)).fetchall()
            standings,players=cwl_master_stats(matches)
            for s in seasons[:12]:
                with conn.transaction():
                    rows=conn.execute("SELECT payload FROM cwl_match_archive WHERE season=%s",(s,)).fetchall()
                season_matches.extend((s,x[0]) for x in rows)
                _,ps=cwl_master_stats([x[0] for x in rows])
                records.append((s,sum(x["stars"] for x in ps.values()),sum(x["used"] for x in ps.values()),sum(x["expected"]-x["used"] for x in ps.values())))
    except (ValueError,TypeError): abort(400)
    except Exception as exc:
        from werkzeug.exceptions import HTTPException
        if isinstance(exc,HTTPException): raise
        warning="Certaines données sont indisponibles."
    ranking=sorted(players.items(),key=lambda x:(x[1]["score"] is not None,x[1]["score"] or 0,x[1]["stars"]),reverse=True)
    individual=cwl_individual_records(season_matches)
    bonuses=cwl_bonus_candidates(players)
    scenarios=cwl_rank_scenarios(standings,size)
    champions=[(label,max(records,key=lambda x:x[index])) for label,index in (("Étoiles",1),("Attaques",2))] if records else []
    return page("""<div class="hero"><h2>Gestion de la ligue de guerre</h2></div><p class="warn">{{error or ''}} {{warning}}</p><p>Archives observées uniquement. <a href="/cwl">Actualiser les données CWL</a> · <a href="/war-intelligence?kind=cwl">Composition de l'équipe</a></p><form method="get"><input type="month" name="season" value="{{season}}"><select name="size"><option {% if size==15 %}selected{% endif %}>15</option><option {% if size==30 %}selected{% endif %}>30</option></select><select name="day">{% for d in range(1,8) %}<option {% if d==day %}selected{% endif %}>{{d}}</option>{% endfor %}</select><button>Afficher</button></form><section><h2>Rotation et plan quotidien · journée {{day}}</h2><p>Choisir exactement {{size}} joueurs. {{ "Inscriptions CWL archivées vérifiées." if registered else "Inscriptions non confirmées : effectif actuel utilisé à titre provisoire." }} Les cibles et consignes sont indicatives, sans modification dans le jeu.</p><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><table><tr><th>Choix</th><th>Joueur</th><th>HDV</th><th>Équipe</th><th>Cible</th><th>Consigne</th></tr>{% for t,m in members.items() %}<tr><td><input type="checkbox" name="selected" value="{{t}}" {% if t not in eligible %}disabled{% endif %} {% if t in rotation or (not rotation and team.get(t)=='Titulaire') %}checked{% endif %}></td><td>{{m.name}}</td><td>{{m.townHallLevel}}</td><td>{{team.get(t,'N/D')}}</td><td><input name="target_{{t}}" maxlength="80" value="{{rotation.get(t,('',''))[0]}}"></td><td><input name="note_{{t}}" maxlength="300" value="{{rotation.get(t,('',''))[1]}}"></td></tr>{% endfor %}</table><button>Enregistrer la journée</button></form>{% for d,a,stamp in history %}<p>J{{d}} · {{a}} · {{stamp}}</p>{% endfor %}</section><section><h2>Adversaires et classement observé</h2>{% for m in opponents %}<p>{{m.name}} · {{m.members|length}} inscrits</p>{% endfor %}<table><tr><th>Clan</th><th>Étoiles avec bonus</th><th>Victoires</th><th>Guerres</th><th>Scénario +10 étoiles</th></tr>{% for r in standings %}<tr><td>{{r.name}}</td><td>{{r.stars}}</td><td>{{r.wins}}</td><td>{{r.wars}}</td><td>{{r.stars+10}}</td></tr>{% endfor %}</table></section><section><h2>Scénarios de classement</h2><p>Projection indépendante par clan, de zéro à un maximum théorique de 3 étoiles par base et 10 de bonus par guerre restante. Les maxima ne sont pas simultanément réalisables.</p>{% for name,low,high in scenarios %}<p>{{name}} : {{low}} à {{high}} étoiles</p>{% endfor %}</section><section><h2>Évaluation et bonus consultatifs</h2><p>Candidats : au moins trois guerres observées et aucune attaque manquée.</p>{% for t,r in bonuses %}<p>{{members.get(t,{}).get("name",t)}} · {{r.stars}} étoiles · score {{r.score}}</p>{% else %}<p>Aucun candidat confirmé.</p>{% endfor %}<p>Score guerrier existant, minimum trois guerres. Aucun bonus distribué automatiquement.</p><table><tr><th>Joueur</th><th>Étoiles</th><th>Participation</th><th>Score</th></tr>{% for t,r in ranking %}<tr><td>{{members.get(t,{}).get('name',t)}}</td><td>{{r.stars}}</td><td>{{r.participation}}%</td><td>{{r.score if r.score is not none else 'N/D'}}</td></tr>{% endfor %}</table></section><section><h2>Records individuels CWL · 12 saisons archivées</h2><table><tr><th>Joueur</th><th>Étoiles</th><th>Triples</th><th>Attaques</th><th>Manquées</th><th>Meilleure saison</th></tr>{% for t,r in individual.items() %}<tr><td>{{r.name}}</td><td>{{r.stars}}</td><td>{{r.triples}}</td><td>{{r.used}}</td><td>{{r.missed}}</td><td>{{r.best}} ★ · {{r.season}}</td></tr>{% else %}<tr><td colspan="6">Aucune guerre terminée archivée.</td></tr>{% endfor %}</table></section><section><h2>Comparaison des saisons et records observés</h2>{% for label,r in champions %}<p>Record {{label}} : {{r[0]}} · {{r[1] if label=="Étoiles" else r[2]}}</p>{% endfor %}<table><tr><th>Saison</th><th>Étoiles</th><th>Attaques</th><th>Manquées</th></tr>{% for s,stars,used,missed in records %}<tr><td>{{s}}</td><td>{{stars}}</td><td>{{used}}</td><td>{{missed}}</td></tr>{% endfor %}</table></section>""",season=season,size=size,day=day,members=members,team=team,rotation=rotation,history=history,opponents=opponents,standings=standings,ranking=ranking,records=records,error=error,warning=warning,eligible=eligible,registered=registered,bonuses=bonuses,scenarios=scenarios,champions=champions,individual=individual)


def cwl_bonus_candidates(players):
    return sorted(((t,r) for t,r in players.items() if r["wars"]>=3 and r["used"]==r["expected"] and r["score"] is not None),key=lambda x:(x[1]["score"],x[1]["stars"],x[1]["used"]),reverse=True)

def cwl_rank_scenarios(standings,size):
    return [(r["name"],r["stars"],r["stars"]+max(0,7-r["wars"])*(3*size+10)) for r in standings]


def cwl_individual_records(season_matches):
    totals={};seen=set()
    for season,w in season_matches:
        if w.get("state")!="warEnded": continue
        a,b=w.get("clan",{}),w.get("opponent",{})
        if b.get("tag")==TAG: a,b=b,a
        if a.get("tag")!=TAG: continue
        key=(season,w.get("endTime"),b.get("tag"))
        if key in seen: continue
        seen.add(key)
        for m in a.get("members",[]):
            t=m["tag"]; attacks=m.get("attacks",[])[:1]
            r=totals.setdefault(t,dict(name=m.get("name",t),stars=0,triples=0,used=0,missed=0,seasons={}))
            stars=sum(x.get("stars",0) for x in attacks)
            r["stars"]+=stars;r["triples"]+=sum(x.get("stars")==3 for x in attacks)
            r["used"]+=len(attacks);r["missed"]+=1-len(attacks)
            r["seasons"][season]=r["seasons"].get(season,0)+stars
    for r in totals.values():
        r["season"],r["best"]=max(r["seasons"].items(),key=lambda x:(x[1],x[0]))
    return dict(sorted(totals.items(),key=lambda x:(x[1]["stars"],x[1]["triples"]),reverse=True))


@app.route("/premium-players")
@auth
def premium_players():
    from flask import jsonify
    clan,error=api(clanpath())
    if error: return jsonify({"players":[],"unavailable":True}),503
    return jsonify({"players":[{"name":m.get("name",""),"tag":m["tag"],"hdv":m.get("townHallLevel"),"role":m.get("role","")} for m in clan.get("memberList",[]) if m.get("tag")]})

@app.route("/premium-experience.js")
@auth
def premium_experience_js():
    from pathlib import Path
    return Response(Path(__file__).with_name("premium-experience.js").read_text(encoding="utf-8"),mimetype="application/javascript")


@app.get("/war-push.js")
@auth
def war_push_js():
    from pathlib import Path
    return Response(Path(__file__).with_name("war-push.js").read_text(encoding="utf-8"), mimetype="application/javascript")


legacy_closed,login_personal,account_rate_limit=install_accounts(
    app,db,lambda:api(clanpath()),page,login_history_init,roster_init)

from war_push import register as register_war_push
register_war_push(app, auth, db, lambda *a, **kw: api(*a, **kw), clanpath, TAG)
