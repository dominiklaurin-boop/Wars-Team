import os, secrets, hmac, time, re, ipaddress
from functools import wraps
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor
import requests
from flask import Flask, request, session, redirect, render_template_string, abort
app=Flask(__name__)
app.secret_key=os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_SECURE=True,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE="Lax")
TAG="#2GJCVQP2P"
BASE="https://api.clashofclans.com/v1"
cache={}
def api(path):
    token=os.environ.get("COC_TOKEN","").strip()
    if not token: return {}, "Clé Supercell non configurée."
    if not token.isascii() or any(ch.isspace() for ch in token): return {}, "Format de clé API invalide."
    old=cache.get(path)
    if old and time.monotonic()-old[0]<900: return old[1],None
    try:
        r=requests.get(BASE+path,headers={"Authorization":"Bearer "+token},timeout=12)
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
        data=r.json(); cache[path]=(time.monotonic(),data); return data,None
    except (requests.RequestException, ValueError): return {}, "API temporairement inaccessible."
def clanpath(s=""): return "/clans/"+quote(TAG,safe="")+s
def auth(f):
    @wraps(f)
    def inner(*a,**kw):
        if not session.get("ok") or not os.environ.get("CHEF_PASSWORD"): return redirect("/login")
        return f(*a,**kw)
    return inner
STYLE="""<meta name="viewport" content="width=device-width,initial-scale=1"><style>*{box-sizing:border-box}body{background:#151515;color:#eee;font:16px system-ui;margin:0}header{background:#242020;border-bottom:3px solid #b98a32;padding:22px}main{max-width:1150px;margin:auto;padding:22px}h1,h2,h3,a{color:#eac46b}a{text-decoration:none}nav{display:flex;gap:18px;flex-wrap:wrap}section{background:#222;border:1px solid #51432d;border-radius:12px;padding:20px;margin:18px 0;overflow:auto}table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:12px;border-bottom:1px solid #444}button{background:#a32929;color:white;border:0;padding:12px 20px;border-radius:8px;cursor:pointer}input{display:block;padding:12px;margin:12px 0;width:100%;max-width:380px}small{color:#bbb}.warn{color:#ffb96c}.cards{display:flex;flex-wrap:wrap;gap:16px}.stat{flex:1;min-width:140px;background:#292929;padding:18px;border-radius:8px}body{background:radial-gradient(ellipse at top,#39231e,#151515 55%);min-height:100vh}header{background:linear-gradient(110deg,#361b1b,#242020)}.podium{display:flex;align-items:end;gap:12px;justify-content:center;flex-wrap:wrap}.podium article{flex:1;min-width:130px;text-align:center;padding:20px;background:linear-gradient(#403020,#252525);border:1px solid #b98a32;border-radius:12px}.bar{background:#ad7930;height:12px;border-radius:8px}tr:hover{background:#38302a}button:hover{background:#c13a3a}details{margin:12px 0}progress{accent-color:#c99b45;width:100%}</style>"""
def page(body,**ctx):
    return render_template_string(STYLE+'<header><h1>⚔ Wars Team</h1><nav><a href="/">Clan</a><a href="/war">Guerres</a><a href="/warlog">Historique guerres</a><a href="/cwl">CWL</a><a href="/capital">Capitale</a><a href="/logout">Déconnexion</a></nav></header><main>'+body+'</main>',**ctx)
@app.route("/health")
def health(): return "OK"
@app.route("/login",methods=["GET","POST"])
def login():
    password=os.environ.get("CHEF_PASSWORD","")
    error=""
    if request.method=="POST":
        if password and hmac.compare_digest(request.form.get("password","").encode(),password.encode()):
            session.clear();session["ok"]=True;session["csrf"]=secrets.token_hex(24);return redirect("/")
        time.sleep(1);error="Connexion refusée."
    return page('<section><h2>Accès réservé aux chefs</h2>{% if configured %}<form method="post"><input type="password" name="password" placeholder="Mot de passe" required autocomplete="current-password"><button>Connexion</button></form>{% else %}<p>Configuration sécurisée en cours.</p>{% endif %}<p class="warn">{{error}}</p></section>',configured=bool(password),error=error)
@app.route("/logout")
def logout(): session.clear();return redirect("/login")
@app.post("/refresh")
@auth
def refresh():
    if not hmac.compare_digest(request.form.get("csrf",""),session.get("csrf","!")): abort(403)
    cache.clear();return redirect("/")
@app.route("/")
@auth
def index():
    d,e=api(clanpath())
    members=sorted(d.get("memberList",[]),key=lambda m:m.get("donations",0),reverse=True)
    return page('<h2>{{d.get("name","Clan Wars Team")}} · {{tag}}</h2><p class="warn">{{e or ""}}</p><div class="cards"><div class="stat">Membres<br><h2>{{d.get("members","—")}}</h2></div><div class="stat">Niveau du clan<br><h2>{{d.get("clanLevel","—")}}</h2></div><div class="stat">Victoires<br><h2>{{d.get("warWins","—")}}</h2></div></div><section><form method="post" action="/refresh"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>Actualiser</button></form><h2>Podium des donateurs</h2><div class="podium">{% for m in members[:3] %}<article><h2>{{["🥇","🥈","🥉"][loop.index0]}}</h2><a href="{{url_for("player",tag=m.tag.lstrip("#"))}}">{{m.name}}</a><h3>{{m.donations}} dons</h3></article>{% endfor %}</div><h2>Graphique des dons</h2><details open><summary>Afficher / masquer</summary>{% for m in members[:10] %}<p>{{m.name}} · {{m.donations}}<div class="bar" title="{{m.donations}} dons" style="width:{{100*m.donations/[members[0].donations,1]|max}}%"></div></p>{% endfor %}</details><h2>Classement des dons</h2><table><tr><th>Joueur</th><th>HDV</th><th>Trophées</th><th>Dons</th><th>Reçus</th></tr>{% for m in members %}<tr><td><a href="{{url_for("player",tag=m.tag.lstrip("#"))}}">{{m.name}}</a></td><td>{{m.townHallLevel}}</td><td>{{m.trophies}}</td><td>{{m.donations}}</td><td>{{m.donationsReceived}}</td></tr>{% endfor %}</table></section><small>V2 · Cache de 15 minutes lors des consultations. Historique quotidien durable non configuré.</small>',d=d,e=e,tag=TAG,members=members)
@app.route("/player/<tag>")
@auth
def player(tag):
    clan,e=api(clanpath())
    if e: return page('<p>{{e}}</p>',e=e),503
    if "#"+tag not in [m.get("tag") for m in clan.get("memberList",[])]: abort(404)
    d,e=api("/players/"+quote("#"+tag,safe=""))
    return page('<h2>{{d.get("name","Joueur")}}</h2><p>{{e or ""}}</p><p>HDV {{d.get("townHallLevel","—")}} · Trophées {{d.get("trophies","—")}}</p>{% for key,label in groups %}<section><h2>{{label}}</h2><table><tr><th>Nom</th><th>Niveau</th><th>Maximum</th><th>Progression</th></tr>{% for item in d.get(key,[]) %}<tr><td>{{item.name}}</td><td>{{item.level}}</td><td>{{item.maxLevel}}</td><td><progress value="{{item.level}}" max="{{item.maxLevel or 1}}"></progress></td></tr>{% endfor %}</table></section>{% endfor %}',d=d,e=e,groups=[("heroes","Héros"),("troops","Troupes et familiers"),("spells","Sorts"),("heroEquipment","Équipements")])
WAR='<p class="warn">{{e or ""}}</p>{% if d.get("clan") %}<section><h2>{{d.clan.name}} — {{d.opponent.name}}</h2><p>{{d.clan.stars}} ★ / {{d.opponent.stars}} ★ · {{d.state}}</p><table><tr><th>Joueur</th><th>Attaques</th><th>Étoiles</th><th>{% if d.state=="warEnded" %}Manquées{% else %}Restantes{% endif %}</th></tr>{% for m in d.clan.members|sort(attribute="mapPosition") %}<tr><td>{{m.name}}</td><td>{{m.get("attacks",[])|length}}</td><td>{{m.get("attacks",[])|sum(attribute="stars")}}</td><td>{{[0,d.get("attacksPerMember",1)-(m.get("attacks",[])|length)]|max}}</td></tr>{% endfor %}</table></section>{% endif %}'
@app.route("/war")
@auth
def war():
    d,e=api(clanpath("/currentwar"));return page("<h2>Guerre actuelle</h2>"+WAR,d=d,e=e)
@app.route("/cwl")
@auth
def cwl():
    d,e=api(clanpath("/currentwar/leaguegroup"))
    return page('<h2>Ligue de guerre</h2><p>{{e or ""}}</p><p>Saison : {{d.get("season","—")}}</p><section>{% for c in d.get("clans",[]) %}<p>{{c.name}} · {{c.tag}}</p>{% endfor %}</section>{% for r in d.get("rounds",[]) %}<section>Ronde {{loop.index}}{% for t in r.warTags if t!="#0" %}<p><a href="{{url_for("leaguewar",tag=t.lstrip("#"))}}">{{t}}</a></p>{% endfor %}</section>{% endfor %}',d=d,e=e)
@app.route("/cwl/<tag>")
@auth
def leaguewar(tag):
    group,e=api(clanpath("/currentwar/leaguegroup"))
    if e or "#"+tag not in [t for r in group.get("rounds",[]) for t in r.get("warTags",[])]: abort(404)
    d,e=api("/clanwarleagues/wars/"+quote("#"+tag,safe=""))
    if d.get("opponent",{}).get("tag")==TAG: d=dict(d,clan=d["opponent"],opponent=d["clan"])
    return page(WAR,d=d,e=e)
@app.route("/capital")
@auth
def capital():
    d,e=api(clanpath("/capitalraidseasons?limit=5"))
    return page('<h2>Raids de capitale</h2><p>{{e or ""}}</p>{% for r in d.get("items",[]) %}<section><h3>{{r.startTime}} · {{r.state}}</h3><p>Or de capitale : {{r.capitalTotalLoot}}</p><table><tr><th>Joueur</th><th>Attaques</th><th>Or</th></tr>{% for m in r.get("members",[])|sort(attribute="capitalResourcesLooted",reverse=true) %}<tr><td>{{m.name}}</td><td>{{m.attacks}}</td><td>{{m.capitalResourcesLooted}}</td></tr>{% endfor %}</table></section>{% endfor %}',d=d,e=e)

@app.route("/warlog")
@auth
def warlog():
    d,e=api(clanpath("/warlog?limit=50"))
    return page('<h2>Historique des guerres</h2><p class="warn">{{e or ""}}</p><section><table><tr><th>Date de fin</th><th>Adversaire</th><th>Résultat</th><th>Étoiles</th></tr>{% for w in d.get("items",[]) %}<tr><td>{{w.endTime}}</td><td>{{w.opponent.name}}</td><td>{{w.get("result","—")}}</td><td>{{w.clan.stars}} / {{w.opponent.stars}}</td></tr>{% endfor %}</table></section><small>Le journal officiel ne contient pas le détail des attaques individuelles des anciennes guerres.</small>',d=d,e=e)
