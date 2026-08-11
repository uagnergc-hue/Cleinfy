import importlib.util, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

TMP = tempfile.TemporaryDirectory()
os.environ['DATA_DIR'] = TMP.name
os.environ['DATABASE_URL'] = ''
os.environ['CLEINFY_ADMIN_PASSWORD'] = 'AdminTeste#2026'
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('cleinfy_server_real_patterns', ROOT/'server.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class RadarRealPatternTests(unittest.TestCase):
    def setUp(self):
        server.SEARCH_RESULT_CACHE.clear()
        server.SEARXNG_URL = ''
        server.DIRECT_SEARCH_ENABLED = True

    def test_real_public_urls_are_accepted(self):
        # URLs observadas em resultados públicos reais em 10/08/2026.
        samples = {
            'facebook': 'https://www.facebook.com/groups/1448336462046730/',
            'whatsapp': 'https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw',
            'telegram': 'https://t.me/RioDeJaneiro_RJ',
        }
        for network, url in samples.items():
            ok, canonical = server.canonical_group_url(network, url)
            self.assertTrue(ok, (network, url))
            self.assertTrue(canonical.startswith('https://'))

    def test_embedded_whatsapp_invite_is_extracted_from_forum_snippet(self):
        raw = '''
        <li class="b_algo"><h2><a href="https://www.autoyas.com/BR/Volta-Redonda/VR-Consultoria-Do-CARRO">VR Consultoria do CARRO</a></h2>
        <p>Carros zero km e seminovos RJ e SP. Grupo de ofertas no WHATSAPP.
        Segue o link: https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw</p></li>
        '''
        rows = server._extract_search_anchors(raw)
        urls = {r['url'] for r in rows}
        self.assertIn('https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw', urls)

    def test_embedded_urls_survive_html_and_percent_encoding(self):
        raw = '''<div>
        https%3A%2F%2Fchat.whatsapp.com%2FI5AMp67Hoie8eDTMK8S0kO
        &lt;span&gt;https://t.me/RioDeJaneiro_RJ&lt;/span&gt;
        https:\\/\\/www.facebook.com\\/groups\\/1448336462046730\\/
        </div>'''
        urls = {r['url'] for r in server._extract_search_anchors(raw)}
        self.assertIn('https://chat.whatsapp.com/I5AMp67Hoie8eDTMK8S0kO', urls)
        self.assertIn('https://t.me/RioDeJaneiro_RJ', urls)
        self.assertIn('https://www.facebook.com/groups/1448336462046730/', urls)

    def test_bing_rss_provider_exists(self):
        url = server._direct_search_url('bingrss', 'carros rio de janeiro', 1)
        self.assertIn('bing.com/search?', url)
        self.assertIn('format=rss', url)

    def test_telegram_channel_semantics_are_rejected_but_group_is_kept(self):
        channel = [{'url':'https://t.me/rio_agora','title':'Rio de Janeiro, Agora!','content':'2.31K subscribers - canal de notícias'}]
        group = [{'url':'https://t.me/RioDeJaneiro_RJ','title':'Grupo Telegram RJ','content':'149 members, 10 online - SuperGrupo regional do RJ'}]
        calls = {'n': 0}
        def fake_page(query, page):
            calls['n'] += 1
            return (channel + group, 1, [])
        with patch.object(server, '_direct_group_page', side_effect=fake_page):
            results, *_ = server.search_public_groups('telegram','rio','Rio de Janeiro',1,1,10)
        urls = {r['url'] for r in results}
        self.assertIn('https://t.me/RioDeJaneiro_RJ', urls)
        self.assertNotIn('https://t.me/rio_agora', urls)

    def test_search_consumes_embedded_whatsapp_url_not_directory_target(self):
        rows = server._extract_search_anchors('''
          <a href="https://www.autoyas.com/BR/Volta-Redonda/VR-Consultoria-Do-CARRO">VR Consultoria do CARRO</a>
          <div>grupo no WHATSAPP de carros RJ: https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw</div>
        ''')
        with patch.object(server, '_direct_group_page', return_value=(rows,1,[])):
            results, *_ = server.search_public_groups('whatsapp','carros','Rio de Janeiro',1,1,10)
        self.assertEqual([r['url'] for r in results], ['https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw'])

if __name__ == '__main__':
    unittest.main()
