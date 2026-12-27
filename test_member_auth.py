"""Parcours V31 dans le PostgreSQL éphémère de GitHub Actions."""
import os
import re
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash
import app
from member_auth import ADMIN_TAG


@unittest.skipUnless(os.getenv("TEST_PERSONAL_ACCOUNTS")=="yes","PostgreSQL de test requis")
class AccountsTest(unittest.TestCase):
    def test_migration_and_personal_access(self):
        admin={"tag":ADMIN_TAG,"name":"Kinim0d1","role":"leader"}
        member={"tag":"#MEM","name":"Joueur Test","role":"member"}
        deputy={"tag":"#ADJ","name":"Chef adjoint test","role":"coLeader"}
        elder={"tag":"#ELDER","name":"Aîné test","role":"admin"}
        clan={"memberList":[member,deputy,elder,admin]}
        chief=app.app.test_client()
        player=app.app.test_client()
        legacy=app.app.test_client()

        def post(client,path,**fields):
            with client.session_transaction() as state:
                fields["csrf"]=state.get("csrf","")
            return client.post(path,data=fields)

        with patch.object(app,"api",return_value=(clan,None)), patch.dict(os.environ,{"ADMIN_HISTORY_HASH":generate_password_hash("test-code")}):
            self.assertEqual(chief.get("/activer-administrateur").status_code,200)
            self.assertEqual(post(chief,"/activer-administrateur",shared="test-only",admin_code="test-code",new="admin-test-password").status_code,302)
            self.assertEqual(chief.get("/comptes-joueurs").status_code,200)
            self.assertEqual(chief.post("/comptes-joueurs",data={"action":"cutover"}).status_code,403)
            issued=post(chief,"/comptes-joueurs",action="create",tag=member["tag"])
            self.assertEqual(issued.status_code,200)
            secret=re.search(r"<code>([^<]+)</code>",issued.get_data(as_text=True)).group(1)
            for path in ("/login","/login?mode=migration"):
                html=player.get(path).get_data(as_text=True)
                self.assertIn('<select id="chefName"',html)
                self.assertLess(html.index('value="'+ADMIN_TAG+'"'),html.index('value="#ADJ"'))
                self.assertNotIn('value="#MEM"',html)
                self.assertNotIn('value="#ELDER"',html)
            self.assertIn("Sélectionne un chef",post(player,"/login",username=member["tag"],password=secret).get_data(as_text=True))
            self.assertEqual(post(player,"/login",username=ADMIN_TAG,password="admin-test-password").location,"/")
            player.get("/logout")
            player.get("/login?mode=joueur")
            self.assertEqual(post(player,"/login?mode=joueur",username=member["name"],password="WarsTeam").status_code,200)
            self.assertEqual(post(player,"/login?mode=joueur",username=member["name"],password="WarsTeam",activation_code=secret).status_code,302)
            self.assertTrue(player.get("/comptes-joueurs").location.endswith("/mon-mot-de-passe"))
            self.assertTrue(player.get("/").location.endswith("/mon-mot-de-passe"))
            self.assertEqual(post(player,"/mon-mot-de-passe",old="WarsTeam",new="é").location,"/")
            long_password="é"*1200
            self.assertEqual(post(player,"/mon-mot-de-passe",old="é",new=long_password).location,"/")
            player.get("/logout")
            player.get("/login?mode=joueur")
            self.assertEqual(post(player,"/login?mode=joueur",username=member["name"],password=long_password).location,"/")
            home=player.get("/")
            self.assertEqual(home.status_code,200)
            self.assertIn("Bienvenue, Joueur Test",home.get_data(as_text=True))
            self.assertEqual(player.get("/mon-compte").status_code,200)
            self.assertEqual(player.get("/comptes-joueurs").status_code,403)
            self.assertEqual(player.get("/members").status_code,403)
            self.assertEqual(post(player,"/mon-compte",status="absent",start="2026-12-22",end="2026-12-23",tag=ADMIN_TAG).status_code,302)
            with app.db() as conn:
                self.assertEqual(conn.execute("SELECT tag FROM member_absences WHERE start_day='2026-12-22' AND tag=%s",(member["tag"],)).fetchone()[0],member["tag"])
            for role,expected in [("admin","aine"),("coLeader","adjoint"),("leader","chef")]:
                member["role"]=role
                self.assertEqual(player.get("/mon-compte").status_code,200)
                with player.session_transaction() as state:
                    self.assertEqual(state["personal_role"],expected)
                self.assertEqual(player.get("/login-history").status_code,403)
            reset=post(chief,"/comptes-joueurs",action="reset",tag=member["tag"])
            new_code=re.search(r"<code>([^<]+)</code>",reset.get_data(as_text=True)).group(1)
            self.assertNotEqual(secret,new_code)
            player.get("/login")
            self.assertEqual(post(player,"/login",username=member["tag"],password="WarsTeam",activation_code=secret).status_code,200)
            self.assertEqual(post(player,"/login",username=member["tag"],password="WarsTeam",activation_code=new_code).location,"/")
            self.assertEqual(post(chief,"/comptes-joueurs",action="suspend",tag=member["tag"]).status_code,302)
            self.assertTrue(player.get("/mon-compte").location.endswith("/login"))
            with legacy.session_transaction() as state:
                state.update(ok=True,username="Chef historique",csrf="test")
            self.assertEqual(post(chief,"/comptes-joueurs",action="cutover").status_code,302)
            self.assertTrue(legacy.get("/members").location.endswith("/login"))
            self.assertTrue(legacy.get("/login?mode=migration").location.endswith("/login"))
            self.assertEqual(chief.get("/comptes-joueurs").status_code,200)
