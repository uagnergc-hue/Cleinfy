import importlib.util, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

TMP=tempfile.TemporaryDirectory(); os.environ['DATA_DIR']=TMP.name; os.environ['DATABASE_URL']=''; os.environ['CLEINFY_ADMIN_PASSWORD']='AdminTeste#2026'
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('cleinfy_v148', ROOT/'server.py'); server=importlib.util.module_from_spec(spec); spec.loader.exec_module(server)

class FakeHeaders:
    def get(self,k,d=''): return 'text/html; charset=utf-8'
class FakeResp:
    def __init__(self,text,ctype='application/rss+xml'): self.raw=text.encode(); self.headers=FakeHeaders(); self.ctype=ctype
    def __enter__(self): return self
    def __exit__(self,*a): return False
    def read(self,n=-1): return self.raw if n<0 else self.raw[:n]

class Radar148Regression(unittest.TestCase):
    def setUp(self):
        server.SEARCH_RESULT_CACHE.clear(); server.SEARXNG_URL=''; server.DIRECT_SEARCH_ENABLED=True

    def test_bing_rss_parser_reads_item_links_and_embedded_invites(self):
        rss='''<?xml version="1.0"?><rss><channel>
        <item><title>Facebook Carros RJ</title><link>https://www.facebook.com/groups/1448336462046730/</link><description>grupo carros Rio de Janeiro</description></item>
        <item><title>VR Consultoria do CARRO</title><link>https://www.autoyas.com/BR/Volta-Redonda/488661344580982/VR-Consultoria-Do-CARRO</link><description>Carros zero km e seminovos RJ. https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw</description></item>
        <item><title>Grupo Rio Telegram</title><link>https://t.me/riorj</link><description>510 members, 11 online - grupo Rio de Janeiro</description></item>
        </channel></rss>'''
        rows=server._extract_bing_rss(rss)
        urls={x['url'] for x in rows}
        self.assertIn('https://www.facebook.com/groups/1448336462046730/',urls)
        self.assertIn('https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw',urls)
        self.assertIn('https://t.me/riorj',urls)

    def test_bingrss_direct_page_uses_xml_parser_not_html_anchor_parser(self):
        rss='''<?xml version="1.0"?><rss><channel><item><title>Carros RJ</title><link>https://www.facebook.com/groups/1448336462046730/</link><description>grupo carros</description></item></channel></rss>'''
        with patch.object(server.urllib.request,'urlopen',return_value=FakeResp(rss)):
            rows=server._direct_search_page('bingrss','carros rio de janeiro',1)
        self.assertEqual(rows[0]['url'],'https://www.facebook.com/groups/1448336462046730/')

    def test_secondary_crawl_extracts_whatsapp_from_directory_page(self):
        search_rows=[{'url':'https://www.autoyas.com/BR/Volta-Redonda/exemplo','title':'Carros RJ','content':'grupo whatsapp carros'}]
        html='''<html><body>Carros zero km e seminovos RJ. Entre: https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw</body></html>'''
        with patch.object(server,'_direct_search_page',return_value=search_rows), patch.object(server.urllib.request,'urlopen',return_value=FakeResp(html,'text/html')):
            rows,successes,errors=server._direct_group_page('carros rio de janeiro',1)
        self.assertGreaterEqual(successes,1)
        self.assertIn('https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw',{x['url'] for x in rows})

    def test_exact_real_patterns_flow_through_search_for_all_networks(self):
        samples={
            'facebook':[{'url':'https://www.facebook.com/groups/1448336462046730/','title':'Carros RJ Facebook','content':'grupo carros Rio de Janeiro'}],
            'whatsapp':[{'url':'https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw','title':'Carros zero km e seminovos RJ','content':'grupo whatsapp carros RJ'}],
            'telegram':[{'url':'https://t.me/riorj','title':'Rio de Janeiro - Brazil','content':'510 members, 11 online grupo Rio de Janeiro'}],
        }
        for net,rows in samples.items():
            with patch.object(server,'_direct_group_page',return_value=(rows,1,[])):
                found,*_=server.search_public_groups(net,'carro','rio de janeiro',1,1,10)
            self.assertTrue(found,net)
            self.assertTrue(found[0]['url'].startswith('https://'),net)

if __name__=='__main__': unittest.main()
