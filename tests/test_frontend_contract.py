import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / 'app.js').read_text(encoding='utf-8')
HTML = (ROOT / 'index.html').read_text(encoding='utf-8')
CSS = (ROOT / 'styles.css').read_text(encoding='utf-8')
SERVER = (ROOT / 'server.py').read_text(encoding='utf-8')

class FrontendContractTests(unittest.TestCase):
    def test_all_declared_modules_have_renderer(self):
        block = APP.split('const modules=',1)[1].split('];',1)[0]
        modules = re.findall(r"\['([^']+)','[^']+'", block)
        renderers = set(re.findall(r'renderers\.([A-Za-z0-9_]+)\s*=', APP))
        missing = [m for m in modules if m != 'dashboard' and m not in renderers]
        self.assertEqual(missing, [])
        self.assertEqual(len(modules), 22)

    def test_every_literal_data_action_is_handled(self):
        actions = set(re.findall(r'data-action=["\']([^"\']+)', APP + '\n' + HTML))
        actions.discard('${newAction}')
        # pipeline-stage is intentionally handled by the delegated change listener.
        actions.discard('pipeline-stage')
        action_map = APP.split('function actionMap',1)[1]
        handled = set(re.findall(r"'([^']+)':\(\)=>", action_map))
        self.assertEqual(sorted(actions - handled), [])

    def test_v14_build_is_consistent(self):
        self.assertIn('app.js?v=14.8', HTML)
        self.assertIn('BUILD = "14.8"', SERVER)
        self.assertIn('Cleinfy/14.8', SERVER)
        self.assertNotIn('13.1', HTML + APP + SERVER)

    def test_new_commercial_ui_is_present(self):
        required = [
            'Central de oportunidades', 'Ações recomendadas hoje',
            'Buscas automáticas salvas', 'Histórico recente',
            'Favoritos, coleções, qualidade, notas, tags e verificação de link',
            'Exportar grupos', 'Limpar quebrados', 'Modo demonstração',
            'Últimos consumos', 'Ranking de revendedores', 'Saúde do SaaS',
            'Checklist de venda'
        ]
        for text in required:
            self.assertIn(text, APP)

    def test_mobile_contract_present(self):
        self.assertIn('@media(max-width:820px)', CSS)
        self.assertIn('.mobile-nav', CSS)
        self.assertIn('.radar-search-grid.advanced', CSS)
        self.assertIn('grid-template-columns:1fr', CSS)

    def test_admin_existing_account_role_controls_exist(self):
        self.assertIn('admin-promote-existing', APP)
        self.assertIn('admin-promote-moderator', APP)
        self.assertIn('admin-promote-admin', APP)
        self.assertIn('admin-demote-user', APP)
        self.assertIn('Promover conta existente', APP)
        self.assertIn('Procurar outros 10', APP)
        self.assertIn('seenUrls', APP)

    def test_admin_delete_and_password_reset_controls_exist(self):
        for token in ['admin-reset-password','admin-delete-user','reset-password','Nova senha','Excluir']:
            self.assertIn(token, APP + SERVER)


if __name__ == '__main__':
    unittest.main()
