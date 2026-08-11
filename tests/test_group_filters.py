import importlib.util, json, os, tempfile, unittest, urllib.error
from pathlib import Path
from unittest.mock import patch
TMP=tempfile.TemporaryDirectory(); os.environ['DATA_DIR']=TMP.name; os.environ['DATABASE_URL']=''; os.environ['CLEINFY_ADMIN_PASSWORD']='AdminTeste#2026'
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('cleinfy_server_unit_v14', ROOT/'server.py'); server=importlib.util.module_from_spec(spec); spec.loader.exec_module(server)

class FakeResponse:
    def __init__(self,payload): self.payload=payload
    def __enter__(self): return self
    def __exit__(self,*a): return False
    def read(self,n=-1): return json.dumps(self.payload).encode()

class GroupFilterTests(unittest.TestCase):
    def setUp(self):
        server.SEARCH_WAKE_BAD_UNTIL=0.0
        server.SEARCH_WAKE_OK_UNTIL=0.0
        server.SEARCH_RESULT_CACHE.clear()
        server.DIRECT_SEARCH_ENABLED=True

    def test_facebook_rejects_posts(self):
        good=['https://facebook.com/groups/meugrupo','https://www.facebook.com/groups/123456789/','https://m.facebook.com/groups/grupo.teste/?ref=share']
        bad=['https://facebook.com/groups/meugrupo/posts/123/','https://facebook.com/groups/meugrupo/permalink/123/','https://facebook.com/groups/meugrupo/videos/123/','https://facebook.com/somepage/posts/123/','https://facebook.com/groups/feed/']
        for u in good: self.assertTrue(server.is_facebook_group_url(u)[0],u)
        for u in bad: self.assertFalse(server.is_facebook_group_url(u)[0],u)

    def test_whatsapp_accepts_only_invite_root(self):
        good=['https://chat.whatsapp.com/AbCdEfGhIjKlMnOpQrStUv','https://chat.whatsapp.com/invite/AbCdEfGhIjKlMnOpQrStUv?x=1']
        bad=['https://wa.me/5521999999999','https://www.whatsapp.com/channel/abc','https://chat.whatsapp.com/short','https://facebook.com/groups/x']
        for u in good: self.assertTrue(server.is_whatsapp_group_url(u)[0],u)
        for u in bad: self.assertFalse(server.is_whatsapp_group_url(u)[0],u)

    def test_telegram_rejects_direct_posts(self):
        good=['https://t.me/gruporj','https://t.me/+AbCdEfGhIjKlMnOp','https://telegram.me/joinchat/AbCdEfGhIjKlMnOp']
        bad=['https://t.me/gruporj/123','https://t.me/s/gruporj','https://t.me/share/url?url=x','https://telegram.org/']
        for u in good: self.assertTrue(server.is_telegram_group_url(u)[0],u)
        for u in bad: self.assertFalse(server.is_telegram_group_url(u)[0],u)

    def test_search_is_paged_and_filters_by_selected_network(self):
        server.SEARXNG_URL='http://fake-searx'
        payload={'results':[
            {'title':'Carros RJ','url':'https://www.facebook.com/groups/carrosrj/','content':'grupo carros'},
            {'title':'Post','url':'https://www.facebook.com/groups/carrosrj/posts/99/','content':'post'},
            {'title':'Outro','url':'https://www.facebook.com/groups/outrogrupo/','content':'comunidade'},
        ]}
        with patch.object(server.urllib.request,'urlopen',return_value=FakeResponse(payload)):
            results,next_page,has_more,scanned=server.search_public_groups('facebook','carros','Rio',start_page=1,pages_per_query=2,limit=120)
        self.assertEqual(len(results),2); self.assertEqual(next_page,3); self.assertTrue(has_more); self.assertGreater(scanned,0)
        self.assertTrue(all(r['network']=='Facebook' for r in results))



    def test_large_batches_return_more_than_ten_per_network(self):
        server.SEARXNG_URL='http://fake-searx'
        server.SEARCH_WAKE_OK_UNTIL=0
        def fake_open(req, timeout=35):
            import urllib.parse
            url=req.full_url if hasattr(req,'full_url') else str(req)
            parsed=urllib.parse.urlparse(url); qs=urllib.parse.parse_qs(parsed.query)
            q=(qs.get('q') or [''])[0].lower(); page=int((qs.get('pageno') or ['1'])[0])
            if q=='cleinfy readiness': return FakeResponse({'results':[]})
            rows=[]
            for i in range(20):
                n=page*100+i
                if 'chat.whatsapp.com' in q:
                    target=f'https://chat.whatsapp.com/AbCdEfGhIjKlMnOpQrSt{n}'
                    title=f'WhatsApp carros {n}'
                elif 'site:t.me' in q or 'telegram.me' in q:
                    target=f'https://t.me/grupocarros{n}'
                    title=f'Telegram carros {n}'
                else:
                    target=f'https://www.facebook.com/groups/carros{n}/'
                    title=f'Facebook carros {n}'
                rows.append({'title':title,'url':target,'content':'grupo carros Rio de Janeiro'})
            return FakeResponse({'results':rows})
        with patch.object(server.urllib.request,'urlopen',side_effect=fake_open):
            for network in ('facebook','whatsapp','telegram'):
                server.SEARCH_WAKE_OK_UNTIL=0
                results,_,_,_=server.search_public_groups(network,'carros','Rio de Janeiro',start_page=1,pages_per_query=2,limit=120)
                self.assertEqual(len(results),10,(network,len(results)))
                self.assertEqual(len({r['url'] for r in results}),len(results))

    def test_search_falls_back_when_searx_cold_start_fails(self):
        server.SEARXNG_URL='http://fake-searx'; server.SEARCH_WAKE_OK_UNTIL=0; server.SEARCH_RESULT_CACHE.clear()
        fallback_rows=[{'title':'Carros RJ','url':'https://www.facebook.com/groups/carrosrj/','content':'grupo carros'}]
        def fail_searx(*args, **kwargs):
            raise urllib.error.HTTPError('http://fake-searx',502,'cold start',None,None)
        with patch.object(server.time,'sleep',return_value=None), \
             patch.object(server.urllib.request,'urlopen',side_effect=fail_searx), \
             patch.object(server,'_direct_group_page',return_value=(fallback_rows,1,[])):
            results,next_page,has_more,scanned=server.search_public_groups('facebook','carros','Rio',start_page=1,pages_per_query=1,limit=10)
        self.assertTrue(results)
        self.assertEqual(results[0]['url'],'https://www.facebook.com/groups/carrosrj/')

    def test_partial_search_survives_searx_failure_via_fallback(self):
        server.SEARXNG_URL='http://fake-searx'; server.SEARCH_WAKE_OK_UNTIL=10**20; server.SEARCH_RESULT_CACHE.clear()
        fallback_rows=[{'title':'Grupo real','url':'https://www.facebook.com/groups/gruporeal/','content':'carros rio'}]
        with patch.object(server,'_searx_group_page',side_effect=urllib.error.HTTPError('x',502,'bad',None,None)), \
             patch.object(server,'_direct_group_page',return_value=(fallback_rows,1,[])):
            results,_,_,_=server.search_public_groups('facebook','carros','Rio',start_page=1,pages_per_query=1,limit=10)
        self.assertEqual(len(results),1)

    def test_search_cache_avoids_repeating_external_calls(self):
        server.SEARXNG_URL='http://fake-searx'; server.SEARCH_WAKE_OK_UNTIL=10**20; server.SEARCH_RESULT_CACHE.clear()
        payload={'results':[{'title':'Grupo cache','url':'https://www.facebook.com/groups/grupocache/','content':'carros rio'}]}
        with patch.object(server.urllib.request,'urlopen',return_value=FakeResponse(payload)) as mocked:
            a=server.search_public_groups('facebook','cacheteste','Rio',start_page=1,pages_per_query=1,limit=100)
            first=mocked.call_count
            b=server.search_public_groups('facebook','cacheteste','Rio',start_page=1,pages_per_query=1,limit=100)
            self.assertEqual(mocked.call_count,first); self.assertEqual(a,b)

    def test_next_batch_excludes_already_seen_and_returns_ten_new(self):
        server.SEARXNG_URL='http://fake-searx'; server.SEARCH_WAKE_OK_UNTIL=10**20; server.SEARCH_RESULT_CACHE.clear()
        def fake_open(req, timeout=12):
            import urllib.parse
            url=req.full_url if hasattr(req,'full_url') else str(req)
            parsed=urllib.parse.urlparse(url); qs=urllib.parse.parse_qs(parsed.query)
            page=int((qs.get('pageno') or ['1'])[0]); q=(qs.get('q') or [''])[0].lower()
            rows=[]
            for i in range(20):
                n=(page-1)*20+i
                if 'chat.whatsapp.com' in q: target=f'https://chat.whatsapp.com/AbCdEfGhIjKlMnOpQr{n:04d}'
                elif 't.me' in q or 'telegram.me' in q: target=f'https://t.me/gruporj{n:04d}'
                else: target=f'https://www.facebook.com/groups/gruporj{n:04d}/'
                rows.append({'title':f'Grupo {n}','url':target,'content':'grupo rio'})
            return FakeResponse({'results':rows})
        with patch.object(server.urllib.request,'urlopen',side_effect=fake_open):
            for network in ('facebook','whatsapp','telegram'):
                first, next_page, _, _ = server.search_public_groups(network,'moto','Rio',1,4,10)
                second, _, _, _ = server.search_public_groups(network,'moto','Rio',next_page,4,10,exclude_urls=[x['url'] for x in first])
                self.assertEqual(len(first),10)
                self.assertEqual(len(second),10)
                self.assertTrue(set(x['url'] for x in first).isdisjoint(x['url'] for x in second))

    def test_wake_requires_real_json_search_not_root_html(self):
        server.SEARXNG_URL='http://fake-searx'; server.SEARCH_WAKE_OK_UNTIL=0
        seen=[]
        def fake_open(req, timeout=65):
            url=req.full_url if hasattr(req,'full_url') else str(req); seen.append(url)
            self.assertIn('/search?', url)
            return FakeResponse({'results':[]})
        with patch.object(server.urllib.request,'urlopen',side_effect=fake_open):
            server._ensure_search_service_awake()
        self.assertTrue(seen)
        self.assertGreater(server.SEARCH_WAKE_OK_UNTIL,0)

    def test_all_searx_calls_can_fail_and_fallback_still_returns_group(self):
        server.SEARXNG_URL='http://fake-searx'; server.SEARCH_WAKE_OK_UNTIL=10**20; server.SEARCH_RESULT_CACHE.clear()
        fallback_rows=[{'title':'Grupo Recuperado','url':'https://www.facebook.com/groups/recuperado/','content':'carros rio'}]
        with patch.object(server,'_searx_group_page',side_effect=urllib.error.HTTPError('x',502,'bad',None,None)), \
             patch.object(server,'_direct_group_page',return_value=(fallback_rows,1,[])):
            results,_,_,_=server.search_public_groups('facebook','carros','Rio',1,1,10)
        self.assertTrue(results)

    def test_direct_html_parser_extracts_redirect_and_direct_group_links(self):
        html="""<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fchat.whatsapp.com%2FAbCdEfGhIjKlMnOpQrStUv">WhatsApp Carros RJ</a>
        <a href="https://www.facebook.com/groups/carrosrj/">Facebook Carros RJ</a>"""
        rows=server._extract_search_anchors(html)
        urls={r['url'] for r in rows}
        self.assertIn('https://chat.whatsapp.com/AbCdEfGhIjKlMnOpQrStUv',urls)
        self.assertIn('https://www.facebook.com/groups/carrosrj/',urls)

    def test_fallback_returns_ten_then_ten_without_repeating(self):
        server.SEARXNG_URL=''; server.SEARCH_RESULT_CACHE.clear(); server.DIRECT_SEARCH_ENABLED=True
        for network in ('facebook','whatsapp','telegram'):
            counter={'page':0}
            def fallback(query_text,pageno):
                rows=[]
                base=(pageno-1)*40
                for i in range(40):
                    n=base+i
                    if network=='facebook': url=f'https://www.facebook.com/groups/fallback{n:04d}/'
                    elif network=='whatsapp': url=f'https://chat.whatsapp.com/AbCdEfGhIjKlMnOp{n:06d}'
                    else: url=f'https://t.me/fallbackgrupo{n:04d}'
                    rows.append({'title':f'Grupo {n}','url':url,'content':'grupo carros rio'})
                return rows,1,[]
            with patch.object(server,'_direct_group_page',side_effect=fallback):
                first,next_page,_,_=server.search_public_groups(network,'carros','Rio',1,2,10)
                second,_,_,_=server.search_public_groups(network,'carros','Rio',next_page,2,10,exclude_urls=[x['url'] for x in first])
            self.assertEqual(len(first),10,(network,'first',len(first)))
            self.assertEqual(len(second),10,(network,'second',len(second)))
            self.assertTrue(set(x['url'] for x in first).isdisjoint(x['url'] for x in second),network)

if __name__=='__main__': unittest.main()
