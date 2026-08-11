# Cleinfy V14.8 — Radar Real

Versão de produção revisada da Cleinfy, com Radar multirrede para Facebook, WhatsApp e Telegram.

## Correção principal do Radar

A V14.8 não depende de um único formato de resultado. Ela analisa links principais dos buscadores **e também URLs de grupos que aparecem dentro dos snippets/HTML**. Isso corrige o caso comum em que o buscador aponta para um fórum ou diretório, mas o convite real `chat.whatsapp.com`, `facebook.com/groups` ou `t.me` aparece no texto da página/resultados.

Provedores configurados por padrão: Bing RSS, DuckDuckGo HTML, Bing HTML e Google HTML. SearXNG continua opcional como reforço.

## Testes

Execute:

```bash
python -m unittest discover -s tests -v
```

A build V14.8 contém regressões com padrões e URLs públicas verificadas para as três redes, teste HTTP completo do endpoint do Radar, filtros de grupos, paginação 10 + 10 sem repetição, autenticação, ADM/Moderador, créditos e contratos da interface.

## Render

1. Suba todos os arquivos desta pasta para a raiz do repositório.
2. Faça **Deploy latest commit**.
3. Abra `/health` e confirme `build: 14.8` e `searchFallback: true`.
4. Teste o Radar nas três redes com nicho e cidade.

Consulte `PASSOS_RENDER_V14_7.txt` e `AUDITORIA_V14_7_RADAR_REAL.txt`.
