CLEINFY SEARCH — SEARXNG

Crie um segundo Web Service no Render usando ESTE MESMO repositório:
- Nome: cleinfy-search
- Root Directory: searxng
- Runtime: Docker
- Plano: Free
- Região: Ohio (US East)
- Environment: SEARXNG_SECRET = gere uma chave secreta forte

Depois que ficar Live, teste no navegador:
https://SEU-SERVICO.onrender.com/search?q=cleinfy&format=json

Se aparecer JSON, volte ao serviço principal Cleinfy no Render e adicione:
SEARXNG_URL = https://SEU-SERVICO.onrender.com

O Radar de grupos passará a mostrar resultados públicos dentro do painel.
