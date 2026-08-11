import http.cookiejar, importlib.util, json, os, tempfile, threading, unittest, urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
TMP=tempfile.TemporaryDirectory()
os.environ['DATA_DIR']=TMP.name
os.environ['DATABASE_URL']=''
os.environ['CLEINFY_ADMIN_LOGIN']='uagner.realhttp'
os.environ['CLEINFY_ADMIN_PASSWORD']='AdminRadarReal#2026'
os.environ['SEARXNG_URL']=''
spec=importlib.util.spec_from_file_location('cleinfy_server_http_real',ROOT/'server.py')
server=importlib.util.module_from_spec(spec); spec.loader.exec_module(server)

REAL={
 'facebook': {'name':'MitsuRJ','network':'Facebook','niche':'carro','city':'rio de janeiro','url':'https://www.facebook.com/groups/1448336462046730/','description':'Grupo de proprietários de veículos Mitsubishi no Estado do Rio de Janeiro'},
 'whatsapp': {'name':'Carros zero km e seminovos RJ e SP','network':'WhatsApp','niche':'carro','city':'rio de janeiro','url':'https://chat.whatsapp.com/7hjvr2JQGQ5InJNzVWFpbw','description':'Ofertas de carros zero km e seminovos RJ e SP'},
 'telegram': {'name':'Compra & Venda RIO DE JANEIRO (RJ)','network':'Telegram','niche':'carro','city':'rio de janeiro','url':'https://t.me/mercadoriodejaneirorj','description':'565 members, compra e venda no Rio de Janeiro'},
}

class RadarHttpRealRows(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.httpd=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
  cls.port=cls.httpd.server_address[1]
  cls.thread=threading.Thread(target=cls.httpd.serve_forever,daemon=True); cls.thread.start()
  cls.jar=http.cookiejar.CookieJar(); cls.opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cls.jar))
  req=urllib.request.Request(f'http://127.0.0.1:{cls.port}/api/auth/login',data=json.dumps({'login':'uagner.realhttp','password':'AdminRadarReal#2026'}).encode(),method='POST',headers={'Content-Type':'application/json'})
  with cls.opener.open(req,timeout=5) as r:
   assert r.status==200
 @classmethod
 def tearDownClass(cls):
  cls.httpd.shutdown(); cls.httpd.server_close(); TMP.cleanup()

 def test_each_network_reaches_http_response_with_real_verified_url(self):
  def fake_search(network,niche,city,start_page=1,pages_per_query=4,limit=10,exclude_urls=None):
   key=server.normalize_group_network(network)
   row=dict(REAL[key])
   self.assertTrue(server.canonical_group_url(key,row['url'])[0])
   return [row], start_page+1, True, 7
  with patch.object(server,'search_public_groups',side_effect=fake_search):
   for network in ('facebook','whatsapp','telegram'):
    payload={'network':network,'niche':'carro','city':'rio de janeiro','page':1,'seenUrls':[]}
    req=urllib.request.Request(f'http://127.0.0.1:{self.port}/api/search/groups',data=json.dumps(payload).encode(),method='POST',headers={'Content-Type':'application/json'})
    with self.opener.open(req,timeout=5) as r:
     body=json.loads(r.read().decode())
    self.assertTrue(body['ok'],(network,body)); self.assertEqual(len(body['results']),1)
    self.assertEqual(body['results'][0]['url'],REAL[network]['url'])

if __name__=='__main__': unittest.main()
