import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p


class HttpClient:
    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def req(self, path, method='GET', body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={'Content-Type':'application/json'})
        try:
            with self.opener.open(req, timeout=8) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())


class BackendFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.port = free_port()
        env = os.environ.copy()
        env.update({
            'PORT': str(cls.port), 'DATA_DIR': cls.tmp.name,
            'CLEINFY_ADMIN_LOGIN': 'uagner', 'CLEINFY_ADMIN_NAME': 'Uagner',
            'CLEINFY_ADMIN_PASSWORD': 'AdminTeste#2026', 'DATABASE_URL': '', 'SEARXNG_URL': '',
            'PYTHONUNBUFFERED': '1', 'DIRECT_SEARCH_FALLBACK': '0',
        })
        cls.proc = subprocess.Popen([sys.executable, 'server.py'], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cls.base = f'http://127.0.0.1:{cls.port}'
        for _ in range(80):
            try:
                with urllib.request.urlopen(cls.base + '/health', timeout=1) as r:
                    if r.status == 200: return
            except Exception: time.sleep(.1)
        out = cls.proc.stdout.read() if cls.proc.stdout else ''
        raise RuntimeError('Servidor não iniciou: ' + out)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try: cls.proc.wait(timeout=3)
        except subprocess.TimeoutExpired: cls.proc.kill()
        cls.tmp.cleanup()

    def test_01_health_contract(self):
        c = HttpClient(self.base); code, j = c.req('/health')
        self.assertEqual(code, 200); self.assertEqual(j['build'], '14.8')
        self.assertTrue(j['facebookGroupsOnly']); self.assertTrue(j['strictGroupLinks']); self.assertTrue(j['ownerReady'])
        self.assertEqual(j['groupNetworks'], ['Facebook','WhatsApp','Telegram']); self.assertTrue(j['commercialReady']); self.assertTrue(j['opportunityCenter']); self.assertTrue(j['savedSearches']); self.assertTrue(j['collections'])

    def test_02_signup_requires_manual_login(self):
        c = HttpClient(self.base)
        code, j = c.req('/api/auth/register', 'POST', {'name':'Cliente Teste','login':'cliente.teste','password':'SenhaForte#2026'})
        self.assertEqual(code, 201, j)
        code, j = c.req('/api/me'); self.assertEqual(code, 200); self.assertFalse(j['authenticated'])
        code, j = c.req('/api/auth/login', 'POST', {'login':'cliente.teste','password':'SenhaForte#2026'})
        self.assertEqual(code, 200, j); self.assertEqual(j['user']['login'], 'cliente.teste')

    def test_03_user_data_persists_and_is_isolated(self):
        c = HttpClient(self.base)
        c.req('/api/auth/register','POST',{'name':'Dados Teste','login':'dados.teste','password':'SenhaForte#2026'})
        c.req('/api/auth/login','POST',{'login':'dados.teste','password':'SenhaForte#2026'})
        payload={'data':{'leads':[{'id':'1','name':'A'}],'groups':[],'company':{'name':'Empresa X'}}}
        code,j=c.req('/api/data','PUT',payload); self.assertEqual(code,200,j)
        code,j=c.req('/api/data'); self.assertEqual(j['data']['company']['name'],'Empresa X')

    def test_04_admin_can_adjust_credits(self):
        user = HttpClient(self.base)
        user.req('/api/auth/register','POST',{'name':'Credito Teste','login':'credito.teste','password':'SenhaForte#2026'})
        _,j=user.req('/api/auth/login','POST',{'login':'credito.teste','password':'SenhaForte#2026'}); uid=j['user']['id']
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req(f'/api/admin/users/{uid}','PATCH',{'creditsDelta':25})
        self.assertEqual(code,200,j); self.assertGreaterEqual(j['user']['credits'],25)

    def test_05_radar_networks_require_auth_and_search_service(self):
        c=HttpClient(self.base)
        code,_=c.req('/api/search/groups?niche=carros&city=rio&network=whatsapp'); self.assertEqual(code,401)
        c.req('/api/auth/login','POST',{'login':'dados.teste','password':'SenhaForte#2026'})
        for network in ('facebook','whatsapp','telegram'):
            code,j=c.req(f'/api/search/groups?niche=carros&city=rio&network={network}')
            self.assertEqual(code,503,j)

    def test_06_global_orders_visible_to_admin_and_approvable(self):
        buyer=HttpClient(self.base)
        buyer.req('/api/auth/register','POST',{'name':'Comprador','login':'comprador.v14','password':'SenhaForte#2026'})
        buyer.req('/api/auth/login','POST',{'login':'comprador.v14','password':'SenhaForte#2026'})
        code,j=buyer.req('/api/credits/order','POST',{'packageId':'c20'}); self.assertEqual(code,201,j)
        oid=j['order']['id']
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req('/api/admin/orders'); self.assertEqual(code,200,j)
        self.assertIn(oid,[o['id'] for o in j['orders']])
        code,j=admin.req(f'/api/admin/orders/{oid}/approve','POST',{}); self.assertEqual(code,200,j); self.assertEqual(j['order']['status'],'approved')
        self.assertGreaterEqual(j['target']['credits'],20)

    def test_07_admin_creates_moderator_and_moderator_only_transfers_wallet(self):
        client=HttpClient(self.base)
        client.req('/api/auth/register','POST',{'name':'Cliente Revenda','login':'cliente.revenda','password':'SenhaForte#2026'})
        _,cj=client.req('/api/auth/login','POST',{'login':'cliente.revenda','password':'SenhaForte#2026'}); client_id=cj['user']['id']; before=cj['user']['credits']
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req('/api/admin/staff','POST',{'name':'Moderador Um','login':'mod.um','password':'SenhaForte#2026','role':'moderator','initialCredits':30})
        self.assertEqual(code,201,j); mod_id=j['user']['id']; self.assertEqual(j['user']['credits'],30)
        moderator=HttpClient(self.base); code,j=moderator.req('/api/auth/login','POST',{'login':'mod.um','password':'SenhaForte#2026'}); self.assertEqual(code,200,j)
        code,j=moderator.req('/api/reseller/transfer','POST',{'userId':client_id,'credits':20}); self.assertEqual(code,200,j); self.assertEqual(j['credits'],10); self.assertEqual(j['target']['credits'],before+20)
        code,j=moderator.req('/api/reseller/transfer','POST',{'userId':client_id,'credits':11}); self.assertEqual(code,402,j)
        code,_=moderator.req(f'/api/admin/users/{client_id}','PATCH',{'creditsDelta':999}); self.assertEqual(code,403)
        code,j=admin.req(f'/api/admin/users/{mod_id}','PATCH',{'creditsDelta':40}); self.assertEqual(code,200,j); self.assertEqual(j['user']['credits'],50)

    def test_08_owner_can_create_second_admin(self):
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req('/api/admin/staff','POST',{'name':'ADM Dois','login':'adm.dois','password':'SenhaForte#2026','role':'admin','initialCredits':999})
        self.assertEqual(code,201,j); self.assertEqual(j['user']['role'],'admin'); self.assertEqual(j['user']['credits'],0)

    def test_09_v14_credit_history_and_link_check_guard(self):
        c=HttpClient(self.base)
        c.req('/api/auth/register','POST',{'name':'V14.2 Teste','login':'v14.teste','password':'SenhaForte#2026'})
        c.req('/api/auth/login','POST',{'login':'v14.teste','password':'SenhaForte#2026'})
        code,j=c.req('/api/credits/history'); self.assertEqual(code,200,j); self.assertIsInstance(j['ledger'],list)
        code,j=c.req('/api/groups/check','POST',{'network':'facebook','url':'https://facebook.com/somepage'})
        self.assertEqual(code,400,j)

    def test_10_admin_summary_contains_commercial_metrics(self):
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req('/api/admin/summary'); self.assertEqual(code,200,j)
        summary=j['summary']
        for key in ['radarSearches','searchesByNetwork','searchConfigured','storage','build','resellerRanking']:
            self.assertIn(key,summary)
        self.assertEqual(summary['build'],'14.8')

    def test_11_admin_duplicate_login_is_clear_and_checkable(self):
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req('/api/admin/staff/check-login?login=uagner'); self.assertEqual(code,200,j); self.assertFalse(j['available'])
        code,j=admin.req('/api/admin/staff/check-login?login=novo.mod.v142'); self.assertEqual(code,200,j); self.assertTrue(j['available'])
        code,j=admin.req('/api/admin/staff','POST',{'name':'Duplicado','login':'uagner','password':'SenhaForte#2026','role':'moderator','initialCredits':1})
        self.assertEqual(code,409,j); self.assertEqual(j.get('code'),'LOGIN_TAKEN'); self.assertTrue(j.get('suggestions'))

    def test_12_admin_can_create_available_staff_after_duplicate(self):
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req('/api/admin/staff','POST',{'name':'Novo Moderador','login':'novo.mod.v142','password':'SenhaForte#2026','role':'moderator','initialCredits':12})
        self.assertEqual(code,201,j); self.assertEqual(j['user']['role'],'moderator'); self.assertEqual(j['user']['credits'],12)

    def test_13_search_health_exposes_reliability_flags(self):
        c=HttpClient(self.base); code,j=c.req('/health'); self.assertEqual(code,200,j)
        self.assertEqual(j.get('searchReliability'),'14.8'); self.assertTrue(j.get('searchCache'))

    def test_14_existing_account_can_be_promoted_and_demoted(self):
        client=HttpClient(self.base)
        client.req('/api/auth/register','POST',{'name':'Promover Existente','login':'promover.existente','password':'SenhaForte#2026'})
        _,login=client.req('/api/auth/login','POST',{'login':'promover.existente','password':'SenhaForte#2026'})
        uid=login['user']['id']
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req(f'/api/admin/users/{uid}','PATCH',{'role':'moderator'})
        self.assertEqual(code,200,j); self.assertEqual(j['user']['role'],'moderator')
        code,j=admin.req(f'/api/admin/users/{uid}','PATCH',{'role':'user'})
        self.assertEqual(code,200,j); self.assertEqual(j['user']['role'],'user')


    def test_15_reseller_ranking_counts_real_moderator_transfers(self):
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req('/api/admin/summary'); self.assertEqual(code,200,j)
        row=next((x for x in j['summary']['resellerRanking'] if x['login']=='mod.um'),None)
        self.assertIsNotNone(row,j['summary']['resellerRanking'])
        self.assertGreaterEqual(row['credits'],20)

    def test_16_admin_can_reset_password_and_old_password_stops_working(self):
        user=HttpClient(self.base)
        user.req('/api/auth/register','POST',{'name':'Reset Senha','login':'reset.senha','password':'SenhaAntiga#2026'})
        _,login=user.req('/api/auth/login','POST',{'login':'reset.senha','password':'SenhaAntiga#2026'}); uid=login['user']['id']
        admin=HttpClient(self.base); admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'})
        code,j=admin.req(f'/api/admin/users/{uid}/reset-password','POST',{})
        self.assertEqual(code,200,j); temp=j.get('temporaryPassword',''); self.assertGreaterEqual(len(temp),12)
        old=HttpClient(self.base); code,_=old.req('/api/auth/login','POST',{'login':'reset.senha','password':'SenhaAntiga#2026'}); self.assertEqual(code,401)
        fresh=HttpClient(self.base); code,j=fresh.req('/api/auth/login','POST',{'login':'reset.senha','password':temp}); self.assertEqual(code,200,j)

    def test_17_admin_can_delete_account_but_owner_is_protected(self):
        user=HttpClient(self.base)
        user.req('/api/auth/register','POST',{'name':'Excluir Conta','login':'excluir.conta','password':'SenhaForte#2026'})
        _,login=user.req('/api/auth/login','POST',{'login':'excluir.conta','password':'SenhaForte#2026'}); uid=login['user']['id']
        user.req('/api/data','PUT',{'data':{'leads':[{'id':'x','name':'Teste'}]}})
        admin=HttpClient(self.base); _,me=admin.req('/api/auth/login','POST',{'login':'uagner','password':'AdminTeste#2026'}); owner_id=me['user']['id']
        code,j=admin.req(f'/api/admin/users/{uid}','DELETE'); self.assertEqual(code,200,j); self.assertEqual(j['deleted']['login'],'excluir.conta')
        code,_=HttpClient(self.base).req('/api/auth/login','POST',{'login':'excluir.conta','password':'SenhaForte#2026'}); self.assertEqual(code,401)
        code,j=admin.req('/api/admin/users'); self.assertEqual(code,200,j); self.assertNotIn(uid,[u['id'] for u in j['users']])
        code,_=admin.req(f'/api/admin/users/{owner_id}','DELETE'); self.assertEqual(code,400)

    def test_18_login_limit_is_isolated_per_login(self):
        other=HttpClient(self.base)
        other.req('/api/auth/register','POST',{'name':'Outro Login','login':'limite.outro','password':'SenhaForte#2026'})
        attacker=HttpClient(self.base)
        codes=[]
        for _ in range(21):
            code,_=attacker.req('/api/auth/login','POST',{'login':'limite.alvo','password':'errada'})
            codes.append(code)
        self.assertEqual(codes[-1],429,codes)
        code,j=other.req('/api/auth/login','POST',{'login':'limite.outro','password':'SenhaForte#2026'})
        self.assertEqual(code,200,j)


if __name__ == '__main__': unittest.main()
