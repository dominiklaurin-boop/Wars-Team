"""Comptes personnels, migration et autorisations Wars Team."""
import hmac
import os
import secrets
from datetime import date
from flask import abort, g, redirect, request, session
from werkzeug.security import generate_password_hash, check_password_hash

ADMIN_TAG = "#9GLRUP2PY"
TEMPORARY_PASSWORD = "WarsTeam"

def init_accounts(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS personal_accounts (
        tag text PRIMARY KEY,
        password_hash text NOT NULL,
        must_change boolean NOT NULL DEFAULT true,
        enabled boolean NOT NULL DEFAULT true,
        session_version bigint NOT NULL DEFAULT 1,
        updated_at timestamptz NOT NULL DEFAULT now()
    )""")

def activation_code():
    return secrets.token_urlsafe(24)

def hash_password(password):
    if not isinstance(password, str) or not password:
        raise ValueError("Choisis un mot de passe.")
    return generate_password_hash(password, method="scrypt")

def verify_password(stored, password):
    if not isinstance(password, str) or not password:
        return False
    try:
        return check_password_hash(stored, password)
    except (ValueError, TypeError):
        return False

def role_for(tag, clan_role):
    if tag == ADMIN_TAG:
        return "admin"
    return {"leader": "chef", "coLeader": "adjoint", "admin": "aine", "member": "membre"}.get(clan_role)

ROLES=("membre","aine","adjoint","chef","admin")
LABELS=dict(membre="Membre",aine="Aîné",adjoint="Chef adjoint",chef="Chef",admin="Administrateur")
PUBLIC={"static","login","logout","health","mobile_manifest","mobile_worker","mobile_icon","hero_emblem","premium_experience_js","war_push_js","activate_admin"}
MEMBER_READ={"member_home","rankings","member_password"}
ELDER_READ={"donations","warlog","monthly"}
OFFICER_ROUTES={"index","refresh","war","cwl","leaguewar","capital","strategy","reports","report_archive","compare","progression","player","members_management","war_intelligence","war_planner","cwl_master","save_cwl_team","comments_page","player_comment","ultimate_note_change","notifications","notification_state","member_evaluation","premium_players","championship","confirm_reminder","progression_goal"}

def ensure_schema(conn):
    if conn.execute("SELECT to_regclass('personal_access_state')").fetchone()[0]:
        return
    conn.execute("SELECT pg_advisory_xact_lock(3131001)")
    init_accounts(conn)
    conn.execute("ALTER TABLE personal_accounts ADD COLUMN IF NOT EXISTS role_override text")
    conn.execute("CREATE TABLE IF NOT EXISTS personal_attempts (origin text PRIMARY KEY, since timestamptz NOT NULL, tries int NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS personal_access_state (id integer PRIMARY KEY CHECK(id=1), legacy_closed boolean NOT NULL DEFAULT false)")
    conn.execute("INSERT INTO personal_access_state(id) VALUES (1) ON CONFLICT DO NOTHING")

def safe_post():
    if request.method=="POST":
        token=session.get("csrf")
        if not token or not secrets.compare_digest(request.form.get("csrf","").encode(),token.encode()):
            abort(403)

def csrf_field():
    session.setdefault("csrf",secrets.token_hex(24))
    return '<input type="hidden" name="csrf" value="{{session.csrf}}">'

def install(app,db,roster,page,history_init,roster_init):
    def legacy_closed():
        if not os.environ.get("DATABASE_URL"):
            return False
        try:
            with db() as conn:
                ensure_schema(conn)
                return conn.execute("SELECT legacy_closed FROM personal_access_state WHERE id=1").fetchone()[0]
        except Exception:
            abort(503)

    def members():
        clan,error=roster()
        if error or not isinstance(clan.get("memberList"),list):
            abort(503,description="Liste des membres temporairement indisponible.")
        return clan["memberList"]

    def rate_limit():
        # Une fenêtre par origine, avec expiration même pour les identifiants inconnus.
        with db() as conn:
            ensure_schema(conn)
            conn.execute("DELETE FROM personal_attempts WHERE since<now()-interval '10 minutes'")
            tries=conn.execute("""INSERT INTO personal_attempts VALUES (%s,now(),1)
                ON CONFLICT(origin) DO UPDATE SET tries=personal_attempts.tries+1 RETURNING tries""",
                (request.remote_addr or "unknown",)).fetchone()[0]
        if tries>20: abort(429,description="Trop de tentatives. Réessaie dans dix minutes.")

    def start(member,version):
        session.clear()
        session.update(ok=True,username=member["name"],account_tag=member["tag"],account_version=version,csrf=secrets.token_hex(24))

    def login_personal():
        rate_limit()
        name=request.form.get("username","").strip().casefold()
        found=[m for m in members() if name in (m["name"].casefold(),m["tag"].casefold())]
        if len(found)!=1: return None
        member=found[0]
        with db() as conn:
            row=conn.execute("SELECT password_hash,enabled,session_version,must_change FROM personal_accounts WHERE tag=%s",(member["tag"],)).fetchone()
            if not row or not row[1]: return None
            supplied=request.form.get("password","")
            if row[3]:
                if supplied!=TEMPORARY_PASSWORD: return None
                supplied=request.form.get("activation_code","")
            if not verify_password(row[0],supplied): return None
            history_init(conn)
            conn.execute("INSERT INTO chef_login_history(identifier,display_name) VALUES (%s,%s)",(member["tag"],member["name"]))
        start(member,row[2])
        return redirect("/")

    @app.before_request
    def permissions():
        ep=request.endpoint
        if ep in PUBLIC or ep is None: return
        tag=session.get("account_tag")
        if not tag:
            if ep in {"member_home","member_password","account_admin"}: return redirect("/login")
            if session.get("ok") and legacy_closed():
                session.clear()
                return redirect("/login")
            return
        with db() as conn:
            row=conn.execute("SELECT enabled,must_change,session_version,role_override FROM personal_accounts WHERE tag=%s",(tag,)).fetchone()
        if not row or not row[0] or row[2]!=session.get("account_version"):
            session.clear()
            return redirect("/login")
        member=next((m for m in members() if m["tag"]==tag),None)
        role=role_for(tag,member.get("role")) if member else None
        if not role:
            session.clear()
            return redirect("/login")
        if row[3] and role!="admin":
            role=min((role,row[3]),key=ROLES.index)
        g.member=member
        session.update(username=member["name"],personal_role=role)
        if row[1] and ep!="member_password": return redirect("/mon-mot-de-passe")
        if role=="admin": return
        if ep in {"account_admin","administration","admin_backup","login_history","discipline"} or (ep=="championship" and request.method=="POST"):
            abort(403)
        if role=="chef" or ep in {"member_home","member_password"}: return
        if ep=="index" and role in ("membre","aine"):
            return page("""<div class="hero"><div class="eyebrow">Wars Team · Accueil</div><h2>Bienvenue, {{member.name}}</h2></div>
                <section><h2>Mon joueur</h2><p>HDV {{member.get("townHallLevel","—")}} · {{member.get("trophies","—")}} trophées</p>
                <a href="/mon-compte">Mon compte et mes disponibilités</a></section>
                <section><h2>Le clan</h2><a href="/rankings">Classement du clan</a>
                {% if role=="aine" %} · <a href="/monthly">Performances mensuelles</a> · <a href="/warlog">Journal des guerres</a>{% endif %}</section>""",
                member=member,role=role,home_tools=True)
        if request.method in ("GET","HEAD") and ep in MEMBER_READ: return
        if role in ("aine","adjoint") and request.method in ("GET","HEAD") and ep in ELDER_READ: return
        if role=="adjoint" and ep in OFFICER_ROUTES: return
        abort(403)

    @app.route("/activer-administrateur",methods=["GET","POST"])
    def activate_admin():
        field=csrf_field()
        safe_post()
        error=""
        if request.method=="POST":
            rate_limit()
            shared=os.environ.get("CHEF_PASSWORD","")
            admin_hash=os.environ.get("ADMIN_HISTORY_HASH","")
            candidate=request.form.get("admin_code","")
            if not shared or not admin_hash or not hmac.compare_digest(request.form.get("shared","").encode(),shared.encode()) or len(candidate)>256 or not check_password_hash(admin_hash,candidate):
                abort(403)
            member=next((m for m in members() if m["tag"]==ADMIN_TAG),None)
            if not member: abort(409)
            try: hashed=hash_password(request.form.get("new",""))
            except ValueError as exc: error=str(exc)
            if not error:
                with db() as conn:
                    created=conn.execute("""INSERT INTO personal_accounts(tag,password_hash,must_change) VALUES (%s,%s,false)
                        ON CONFLICT(tag) DO NOTHING RETURNING session_version""",(ADMIN_TAG,hashed)).fetchone()
                    if not created: abort(409,description="Le compte administrateur est déjà activé.")
                start(member,created[0])
                return redirect("/comptes-joueurs")
        return page('<section><h2>Activer Kinim0d1</h2><p>{{error}}</p><form method="post">'+field+
            '<label>Mot de passe commun <input type="password" name="shared" required></label><label>Code administrateur <input type="password" name="admin_code" required></label><label>Nouveau mot de passe personnel <input type="password" name="new" autocomplete="new-password" required></label><button>Activer mon compte</button></form></section>',error=error)

    @app.route("/mon-mot-de-passe",methods=["GET","POST"])
    def member_password():
        field=csrf_field()
        safe_post()
        error=""
        if request.method=="POST":
            rate_limit()
            old=request.form.get("old","")
            new=request.form.get("new","")
            try: hashed=hash_password(new)
            except ValueError as exc: error=str(exc)
            if old==new: error="Choisis un nouveau mot de passe."
            if not error:
                with db() as conn:
                    row=conn.execute("SELECT password_hash,must_change FROM personal_accounts WHERE tag=%s AND enabled AND session_version=%s FOR UPDATE",(session["account_tag"],session["account_version"])).fetchone()
                    if not row: abort(403)
                    if row[1]:
                        if old!=TEMPORARY_PASSWORD: abort(403)
                    elif not verify_password(row[0],old): abort(403)
                    version=conn.execute("UPDATE personal_accounts SET password_hash=%s,must_change=false,session_version=session_version+1,updated_at=now() WHERE tag=%s RETURNING session_version",(hashed,session["account_tag"])).fetchone()[0]
                start(g.member,version)
                return redirect("/")
        return page('<section><h2>Changer mon mot de passe</h2><p>{{error}}</p><form method="post">'+field+
            '<label>Mot de passe actuel ou temporaire <input type="password" name="old" required autocomplete="current-password"></label><label>Nouveau mot de passe <input type="password" name="new" autocomplete="new-password" required></label><button>Enregistrer</button></form></section>',error=error)

    @app.route("/mon-compte",methods=["GET","POST"])
    def member_home():
        field=csrf_field()
        safe_post()
        with db() as conn:
            roster_init(conn)
            if request.method=="POST":
                try:
                    first=date.fromisoformat(request.form.get("start",""))
                    last=date.fromisoformat(request.form.get("end",""))
                except ValueError: abort(400)
                status=request.form.get("status")
                if first>last or status not in ("available","absent"): abort(400)
                conn.execute("INSERT INTO member_absences(tag,start_day,end_day,status) VALUES (%s,%s,%s,%s)",(g.member["tag"],first,last,status))
                return redirect("/mon-compte")
            dates=conn.execute("SELECT start_day,end_day,status FROM member_absences WHERE tag=%s ORDER BY start_day DESC LIMIT 12",(g.member["tag"],)).fetchall()
        return page('<div class="hero"><h2>{{m.name}}</h2><p>{{label}} · {{m.tag}}</p></div><section><h2>Mes statistiques</h2><p>HDV {{m.get("townHallLevel","—")}} · {{m.get("trophies","—")}} trophées · {{m.get("donations","—")}} dons</p><a href="/rankings">Classement du clan</a></section><section><h2>Mes disponibilités</h2><form method="post">'+field+
            '<label>Du <input type="date" name="start" required></label><label>Au <input type="date" name="end" required></label><select aria-label="Disponibilité" name="status"><option value="available">Disponible</option><option value="absent">Absent</option></select><button>Enregistrer</button></form>{% for first,last,status in dates %}<p>{{first}} – {{last}} · {{ "Disponible" if status=="available" else "Absent" }}</p>{% endfor %}</section><p><a href="/mon-mot-de-passe">Changer mon mot de passe</a></p>',m=g.member,label=LABELS[session["personal_role"]],dates=dates)

    @app.route("/comptes-joueurs",methods=["GET","POST"])
    def account_admin():
        field=csrf_field()
        safe_post()
        roster=members()
        secret=None
        with db() as conn:
            closed=conn.execute("SELECT legacy_closed FROM personal_access_state WHERE id=1").fetchone()[0]
            if request.method=="POST":
                action=request.form.get("action")
                tag=request.form.get("tag")
                if action=="cutover":
                    conn.execute("UPDATE personal_access_state SET legacy_closed=true WHERE id=1")
                    return redirect("/comptes-joueurs")
                if tag==ADMIN_TAG or not any(m["tag"]==tag for m in roster): abort(400)
                if action in ("create","reset"):
                    secret=activation_code()
                    hashed=hash_password(secret)
                    if action=="create":
                        row=conn.execute("INSERT INTO personal_accounts(tag,password_hash) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING tag",(tag,hashed)).fetchone()
                    else:
                        row=conn.execute("UPDATE personal_accounts SET password_hash=%s,must_change=true,session_version=session_version+1,updated_at=now() WHERE tag=%s RETURNING tag",(hashed,tag)).fetchone()
                    if not row: abort(409)
                elif action in ("suspend","enable","role"):
                    if action=="role":
                        cap=request.form.get("role") or None
                        if cap and cap not in ROLES[:-1]: abort(400)
                        conn.execute("UPDATE personal_accounts SET role_override=%s,session_version=session_version+1 WHERE tag=%s",(cap,tag))
                    else:
                        conn.execute("UPDATE personal_accounts SET enabled=%s,session_version=session_version+1 WHERE tag=%s",(action=="enable",tag))
                    return redirect("/comptes-joueurs")
                else: abort(400)
            states=dict(conn.execute("SELECT tag,enabled FROM personal_accounts").fetchall())
        return page('<section><h2>Comptes des joueurs</h2>{% if secret %}<p>Mot de passe temporaire : <strong>{{temporary}}</strong>. Code d’activation à transmettre en privé à {{recipient}} : <code>{{secret}}</code></p>{% endif %}<form method="post">'+field+
            '<label>Joueur <select name="tag">{% for m in roster if m.tag!=admin_tag %}<option value="{{m.tag}}">{{m.name}} · {{m.tag}} · {{ ("Actif" if states[m.tag] else "Suspendu") if m.tag in states else "À créer" }}</option>{% endfor %}</select></label><label>Plafond de permissions <select name="role"><option value="">Rôle du jeu</option>{% for k in roles %}<option value="{{k}}">{{labels[k]}}</option>{% endfor %}</select></label><button name="action" value="create">Créer</button><button name="action" value="reset">Réinitialiser</button><button name="action" value="suspend">Suspendre</button><button name="action" value="enable">Réactiver</button><button name="action" value="role">Appliquer les permissions</button></form></section>{% if not closed %}<section><h2>Fin de migration</h2><p>Après avoir activé les comptes des chefs, ferme les connexions par mot de passe commun.</p><form method="post">'+field+'<button name="action" value="cutover">Fermer définitivement l’accès commun</button></form></section>{% endif %}',roster=roster,states=states,roles=ROLES[:-1],labels=LABELS,admin_tag=ADMIN_TAG,temporary=TEMPORARY_PASSWORD,secret=secret,recipient=next((m["name"] for m in roster if m["tag"]==request.form.get("tag")),""),closed=closed)
    return legacy_closed,login_personal,rate_limit
