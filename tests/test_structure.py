import re, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
class StructureTests(unittest.TestCase):
    def test_required_files(self):
        for name in ['server.py','app.js','index.html','styles.css','requirements.txt','render.yaml','Procfile']:
            self.assertTrue((ROOT/name).is_file(),name)
    def test_22_customer_modules(self):
        js=(ROOT/'app.js').read_text(encoding='utf-8'); m=re.search(r"const modules=\[(.*?)\];",js,re.S); self.assertIsNotNone(m)
        ids=re.findall(r"\['([^']+)'",m.group(1)); self.assertEqual(len(ids),22,ids); self.assertEqual(len(set(ids)),22)
    def test_three_group_networks_and_pagination_present(self):
        js=(ROOT/'app.js').read_text(encoding='utf-8'); py=(ROOT/'server.py').read_text(encoding='utf-8')
        for token in ['canonicalFacebookGroupUrl','canonicalWhatsAppGroupUrl','canonicalTelegramGroupUrl','radar-more','Facebook','WhatsApp','Telegram']:
            self.assertIn(token,js)
        for token in ['is_facebook_group_url','is_whatsapp_group_url','is_telegram_group_url','search_public_groups','nextPage','pages_per_query']:
            self.assertIn(token,py)
        html=(ROOT/'index.html').read_text(encoding='utf-8'); self.assertIn('pattern="[A-Za-z0-9._\\-]+"',html)

    def test_v14_commercial_features_present(self):
        js=(ROOT/'app.js').read_text(encoding='utf-8'); py=(ROOT/'server.py').read_text(encoding='utf-8'); css=(ROOT/'styles.css').read_text(encoding='utf-8')
        for token in ['Central de oportunidades','savedSearches','searchHistory','collections','exportGroupsCsv','checkGroupLink','quickOnboarding','quality-score','save-all-radar']:
            self.assertIn(token,js)
        for token in ['/api/groups/check','/api/credits/history','radarSearches','resellerRanking','commercialReady']:
            self.assertIn(token,py)
        for token in ['onboarding-card','opportunity-row','system-grid','plan-strip']:
            self.assertIn(token,css)

    def test_signup_does_not_create_session(self):
        py=(ROOT/'server.py').read_text(encoding='utf-8'); reg=py.split('if p == "/api/auth/register"',1)[1].split('if p == "/api/auth/login"',1)[0]
        self.assertNotIn('create_session(user)',reg); self.assertIn('clear_session()',reg)
    def test_reseller_security_contract_present(self):
        py=(ROOT/'server.py').read_text(encoding='utf-8')
        self.assertIn('/api/reseller/transfer',py); self.assertIn('balance < amount',py); self.assertIn('require_moderator',py); self.assertIn('/api/admin/staff',py); self.assertIn('/api/admin/audit',py)
if __name__=='__main__': unittest.main()
