import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"compras_app"))
os.environ["SUPRIMENTOS_FILE_LOG"]="0"
import app as mod
import purchase_request_routes as routes

class PurchaseRequestIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ,{"ERP_FEATURE_FLAG":"true"}))
        for name,value in (("login_enabled",False),("shared_rbac_enabled",False),
                ("atualizar_skus_automatico",{}),("carregar_fornecedores",{}),
                ("carregar_produtos",{}),("carregar_os_componentes",{}),("proximo_numero_oc",51)):
            self.stack.enter_context(patch.object(mod,name,return_value=value))
        self.client=mod.app.test_client()
        self.id=str(uuid4())
        with self.client.session_transaction() as sess:
            sess["suprimentos_user"]={"id":1,"username":"BUYER","roles":["COMPRADOR"],"role":"COMPRADOR"}
            sess["purchase_requests_csrf"]="csrf"
        self.form={"acao":"salvar","oc_submit_token":"request-order-token","fornecedor":"Fornecedor",
            "allocation_mode":"ESTOQUE","codigo[]":"MAT-001","descricao[]":"Material","unidade[]":"UN",
            "qtd[]":"2","valor[]":"10","desconto[]":"0","frete":"0","purchase_request_ids":json.dumps([self.id]),
            "purchase_requests_csrf":"csrf"}

    def role(self,role):
        with self.client.session_transaction() as sess:
            sess["suprimentos_user"] = dict(sess["suprimentos_user"], roles=[role], role=role)

    def test_central_table_is_buyer_action_surface(self):
        response=self.client.get("/erp/solicitacoes")
        self.assertEqual(200,response.status_code)
        text=response.get_data(as_text=True)
        self.assertIn("Criar O.C. com selecionadas",text)
        self.assertIn('"can_manage": true',text)
        self.assertIn('"can_change_request_dates": true',text)
        self.role("PCP")
        response=self.client.get("/erp/solicitacoes")
        self.assertNotIn("Preparar pedido das selecionadas",response.get_data(as_text=True))
        self.assertIn("Planejamento / PCP",response.get_data(as_text=True))
        self.assertIn("can_edit_origin",response.get_data(as_text=True))
        self.assertIn('"can_change_request_dates": false',response.get_data(as_text=True))

    def test_compact_screen_keeps_details_actions_and_excel_button(self):
        text = self.client.get("/erp/solicitacoes").get_data(as_text=True)
        self.assertIn('id="pr-export"', text)
        self.assertIn('id="pr-details"', text)
        self.assertIn("purchase_requests_compact.css", text)
        self.assertIn("Qtd. / necessidade", text)
        self.assertNotIn("<th>Solicitada em</th>", text)
        self.assertIn("20261011-situacao", text)
        self.assertIn('id="pr-complete-dialog"', text)
        self.assertIn('id="pr-complete-order"', text)
        self.assertIn('id="pr-complete-date"', text)
        self.assertIn('id="pr-request-date-dialog"', text)
        self.assertIn("20261129-horario-edicao", text)
        self.assertIn('id="pr-closed-order-dialog"', text)
        self.role("ADMIN")
        self.assertIn('id="pr-admin-dialog"', self.client.get("/erp/solicitacoes").get_data(as_text=True))

    def test_pcp_can_forward_request_date_changes_to_stock_with_csrf(self):
        self.role("PCP")
        path = "/api/erp/purchase-requests/"+self.id+"/action"
        for action, field in (("ALTERAR_DATA_NECESSIDADE", "needed_at"),
                              ("ALTERAR_DATA_SOLICITACAO", "requested_on")):
            payload = {"action": action, "version": 7, field: "2026-12-10"}
            with self.subTest(action=action), patch.object(mod, "_erp_stock_request", return_value={"ok": True}) as proxy:
                self.assertEqual(403, self.client.post(path, json=payload).status_code)
                proxy.assert_not_called()
                response = self.client.post(path, json=payload, headers={"X-CSRF-Token": "csrf"})
                self.assertEqual(200, response.status_code)
                self.assertEqual(("purchase-requests/"+self.id+"/action", "POST", payload),
                                 proxy.call_args.args)

    def test_completion_preserves_buyer_permission_and_audited_action(self):
        payload = {"action": "ALOCAR_PEDIDO", "version": 7,
                   "purchase_order_id": str(uuid4()), "reason": "Pedido atende"}
        for role in ("COMPRADOR", "ADMIN", "PCP", "COMERCIAL"):
            with self.subTest(role=role):
                self.role(role)
                with patch.object(mod, "_erp_stock_request", return_value={"ok": True}) as proxy:
                    response = self.client.post("/api/erp/purchase-requests/"+self.id+"/action",
                        json=payload, headers={"X-CSRF-Token": "csrf"})
                if role in ("COMPRADOR", "ADMIN"):
                    self.assertEqual(200, response.status_code)
                    self.assertEqual(payload, proxy.call_args.args[2])
                else:
                    self.assertEqual(403, response.status_code)
                    proxy.assert_not_called()

    def test_closed_order_lookup_and_link_require_buyer(self):
        path = "/api/erp/purchase-requests"
        payload = {"action": "VINCULAR_OC_ENCERRADA", "version": 1,
                   "purchase_order_id": str(uuid4()), "reason": "Referência"}
        for role, expected in (("COMPRADOR", 200), ("PCP", 403)):
            with self.subTest(role=role), patch.object(mod, "_erp_stock_request",
                    return_value={"ok": True, "items": []}) as proxy:
                self.role(role)
                self.assertEqual(expected, self.client.get(path+"/closed-orders?q=173").status_code)
                response = self.client.post(path+"/"+self.id+"/action", json=payload,
                                            headers={"X-CSRF-Token": "csrf"})
                self.assertEqual(expected, response.status_code)
                if expected == 200:
                    self.assertEqual("purchase-requests/closed-orders?q=173", proxy.call_args_list[0].args[0])
                    self.assertEqual(payload, proxy.call_args.args[2])
                else:
                    proxy.assert_not_called()

    def test_excel_proxy_forwards_filters_but_not_page(self):
        for role in ("COMPRADOR", "PCP"):
            with self.subTest(role=role):
                self.role(role)
                with patch.object(mod, "_erp_stock_binary_request", return_value=b"PKexcel") as proxy:
                    response = self.client.get("/api/erp/purchase-requests/export.xlsx?origin=PCP&q=vidro&status=SOLICITADA&from=2026-10-01&to=2026-10-31&page=7")
                self.assertEqual(200, response.status_code)
                self.assertTrue(response.data.startswith(b"PK"))
                self.assertIn("attachment", response.headers["Content-Disposition"])
                self.assertEqual("no-store", response.headers["Cache-Control"])
                self.assertNotIn("page=", proxy.call_args.args[0])
                self.assertIn("origin=PCP", proxy.call_args.args[0])
                self.assertIn("from=2026-10-01", proxy.call_args.args[0])
                response.close()

    def test_excel_proxy_reports_backend_error_instead_of_fake_excel(self):
        with patch.object(mod, "_erp_stock_binary_request", side_effect=ValueError("Workflow indisponível")):
            response = self.client.get("/api/erp/purchase-requests/export.xlsx")
        self.assertEqual(400, response.status_code)
        self.assertEqual("Workflow indisponível", response.json["error"])

    def test_excel_requires_authenticated_user(self):
        with self.client.session_transaction() as session:
            session.pop("suprimentos_user", None)
        with patch.object(mod, "_erp_stock_binary_request") as proxy:
            response = self.client.get("/api/erp/purchase-requests/export.xlsx")
        self.assertIn(response.status_code, (401, 403))
        proxy.assert_not_called()

    def test_new_pcp_input_forces_origin_on_backend_and_preserves_actor(self):
        self.role("PCP")
        with patch.object(mod,"_erp_stock_request",return_value={"ok":True,"request":{"id":self.id}}) as proxy:
            response=self.client.post("/api/erp/purchase-requests",json={"sku_codigo":"MAT-001","origin":"ESTOQUE"},headers={"X-CSRF-Token":"csrf"})
        self.assertEqual(200,response.status_code)
        self.assertEqual("purchase-requests",proxy.call_args.args[0])
        self.assertEqual("POST",proxy.call_args.args[1])

    def test_only_explicit_pcp_role_can_submit_not_admin_or_buyer(self):
        for role in ("ADMIN", "ADM", "COMPRADOR", "OPERADOR", "COMERCIAL"):
            with self.subTest(role=role):
                self.role(role)
                with patch.object(mod,"_erp_stock_request") as proxy:
                    response=self.client.post("/api/erp/purchase-requests",json={
                        "sku_codigo":"MAT-001", "roles":["PCP"]},
                        headers={"X-CSRF-Token":"csrf"})
                self.assertEqual(403,response.status_code)
                proxy.assert_not_called()
                page=self.client.get("/erp/solicitacoes").get_data(as_text=True)
                self.assertIn('"can_submit": false',page)

    def test_admin_and_pcp_combined_roles_can_submit(self):
        with self.client.session_transaction() as sess:
            sess["suprimentos_user"]=dict(sess["suprimentos_user"],roles=["ADMIN","PCP"])
        with patch.object(mod,"_erp_stock_request",return_value={"ok":True}) as proxy:
            response=self.client.post("/api/erp/purchase-requests",json={"sku_codigo":"MAT-001"},
                headers={"X-CSRF-Token":"csrf"})
        self.assertEqual(200,response.status_code)
        proxy.assert_called_once()

    def test_work_order_lookup_and_multiple_references_are_forwarded(self):
        self.role("PCP")
        work_orders=[str(uuid4()),str(uuid4())]
        with patch.object(mod,"_erp_stock_request",return_value={"ok":True,"items":[]}) as proxy:
            response=self.client.get("/api/erp/purchase-requests/work-orders?q=3185")
        self.assertEqual(200,response.status_code)
        self.assertEqual("purchase-requests/work-orders?q=3185",proxy.call_args.args[0])
        payload={"sku_codigo":"MAT-001","sector":"PRODUÇÃO","work_order_ids":work_orders}
        with patch.object(mod,"_erp_stock_request",return_value={"ok":True}) as proxy:
            response=self.client.post("/api/erp/purchase-requests",json=payload,
                                      headers={"X-CSRF-Token":"csrf"})
        self.assertEqual(200,response.status_code)
        self.assertEqual(payload,proxy.call_args.args[2])

    def test_duplicate_message_from_stock_is_preserved_for_pcp(self):
        self.role("PCP")
        with patch.object(mod,"_erp_stock_request",side_effect=ValueError(
                "Solicitação duplicada: MAT-001 para O.S. 3185")):
            response=self.client.post("/api/erp/purchase-requests",json={"sku_codigo":"MAT-001"},
                                      headers={"X-CSRF-Token":"csrf"})
        self.assertEqual(400,response.status_code)
        self.assertIn("Solicitação duplicada",response.json["error"])

    def test_no_csrf_no_action(self):
        with patch.object(mod,"_erp_stock_request") as proxy:
            response=self.client.post("/api/erp/purchase-requests/"+self.id+"/action",json={"action":"CANCELAR"})
        self.assertEqual(403,response.status_code)
        proxy.assert_not_called()

    def test_historical_admin_actions_require_admin_and_csrf(self):
        for role in ("ADMIN", "ADM", "COMPRADOR", "PCP", "COMERCIAL"):
            self.role(role)
            for action in ("EXCLUIR_DEFINITIVO", "EDITAR_QUANTIDADE_ADMIN"):
                payload = dict(action=action, version=3, confirmation=self.id, quantity=8)
                with self.subTest(role=role, action=action):
                    with patch.object(mod,"_erp_stock_request",return_value={"ok":True}) as proxy:
                        response=self.client.post("/api/erp/purchase-requests/"+self.id+"/action",
                            json=payload,headers={"X-CSRF-Token":"csrf"})
                    self.assertEqual(200 if role in ("ADMIN","ADM") else 403,response.status_code)
                    if role in ("ADMIN","ADM"):
                        self.assertEqual(payload,proxy.call_args.args[2])
                    else:
                        proxy.assert_not_called()
            page=self.client.get("/erp/solicitacoes").get_data(as_text=True)
            self.assertIn('"can_admin": '+("true" if role in ("ADMIN","ADM") else "false"),page)
            self.assertEqual(role in ("ADMIN","ADM"),'id="pr-admin-dialog"' in page)
        self.role("ADMIN")
        with patch.object(mod,"_erp_stock_request") as proxy:
            response=self.client.post("/api/erp/purchase-requests/"+self.id+"/action",
                json={"action":"EXCLUIR_DEFINITIVO","version":1,"confirmation":self.id})
        self.assertEqual(403,response.status_code)
        proxy.assert_not_called()

    def test_pcp_cannot_treat_even_with_broad_permissions(self):
        self.role("PCP")
        with patch.object(mod,"_erp_stock_request") as proxy:
            response=self.client.post("/api/erp/purchase-requests/"+self.id+"/action",json={"action":"ASSUMIR"},headers={"X-CSRF-Token":"csrf"})
        self.assertEqual(403,response.status_code)
        proxy.assert_not_called()

    def test_requester_edit_and_exclude_actions_are_forwarded_for_stock_ownership_check(self):
        self.role("PCP")
        for action in ("EDITAR", "EXCLUIR"):
            with self.subTest(action=action),patch.object(mod,"_erp_stock_request",return_value={"ok":True}) as proxy:
                response=self.client.post(
                    "/api/erp/purchase-requests/"+self.id+"/action",
                    json={"action":action,"version":1,"reason":"Correção do solicitante"},
                    headers={"X-CSRF-Token":"csrf"},
                )
                self.assertEqual(200,response.status_code)
                proxy.assert_called_once()

    def test_buyer_action_and_notifications(self):
        with patch.object(mod,"_erp_stock_request",return_value={"ok":True,"new":2,"in_progress":3}) as proxy:
            self.assertEqual(200,self.client.get("/api/erp/purchase-requests/notifications").status_code)
            order_options=self.client.get("/api/erp/purchase-requests/"+self.id+"/orders")
            response=self.client.post("/api/erp/purchase-requests/"+self.id+"/action",json={"action":"ASSUMIR","version":1,"reason":"Teste"},headers={"X-CSRF-Token":"csrf"})
        self.assertEqual(200,order_options.status_code)
        self.assertIn("/orders",proxy.call_args_list[1].args[0])
        self.assertEqual(200,response.status_code)
        self.assertTrue(proxy.call_args.args[0].endswith("/action"))

    def test_invalid_proxy_path_rejected(self):
        with patch.object(mod,"_erp_stock_request") as proxy:
            response=self.client.post("/api/erp/purchase-requests/../purchase-orders",json={},headers={"X-CSRF-Token":"csrf"})
        self.assertEqual(404,response.status_code)
        proxy.assert_not_called()

    def test_non_json_upstream_failure_returns_readable_error(self):
        with patch.object(mod,"_erp_stock_request",side_effect=ValueError("Estoque indisponível")):
            response=self.client.get("/api/erp/purchase-requests")
        self.assertEqual(400,response.status_code)
        self.assertIn("Estoque indisponível",response.json["error"])

    def test_prepare_prefills_standard_order_form(self):
        callback=lambda *args: {"items":[{"id":self.id,"sku_codigo":"MAT-001","descricao":"Material",
           "unidade":"UN","quantity":"2.000","needed_at":"2026-10-15"}]}
        result=routes.prefill([self.id],callback,{"roles":["COMPRADOR"]},lambda p:True)
        self.assertEqual([self.id],result["purchase_request_ids"])
        self.assertEqual("2.000",result["itens"][0]["qtd"])
        self.assertEqual("ESTOQUE",result["allocation_mode"])

    def test_parse_ids_rejects_tampered_ids(self):
        for value in ("bad","{}",'["bad"]',json.dumps(["bad"]*101)):
            with self.subTest(value=value),self.assertRaises(ValueError):routes.parse_ids(value)

    def test_saving_draft_keeps_requests_pending_and_ids_persisted(self):
        with patch.object(mod,"registrar_historico") as register,patch.object(mod,"_sync_emitted_legacy_oc_to_erp") as sync,patch.object(mod,"gerar_word") as generate:
            response=self.client.post("/gerar_oc",data=self.form)
        self.assertEqual(302,response.status_code)
        self.assertEqual("rascunho",register.call_args.kwargs["status"])
        self.assertEqual([self.id],register.call_args.args[2]["purchase_request_ids"])
        sync.assert_not_called()
        generate.assert_not_called()

    def test_emit_confirms_before_promoting_legacy_document(self):
        with tempfile.TemporaryDirectory() as temp:
            doc=Path(temp)/"order.docx"
            # Test fixture only; real O.C. generation is covered by existing tests.
            doc.touch()
            form=dict(self.form,acao="imprimir")
            with patch.object(mod,"registrar_historico",return_value={"id":77}) as register,patch.object(mod,"_sync_emitted_legacy_oc_to_erp",return_value={"id":str(uuid4())}) as sync,patch.object(mod,"vincular_documento_erp"),patch.object(mod,"gerar_word",return_value=str(doc)):
                response=self.client.post("/gerar_oc",data=form)
            self.assertEqual(200,response.status_code)
            self.assertEqual("rascunho",register.call_args_list[0].kwargs["status"])
            self.assertEqual("emitido",register.call_args_list[-1].kwargs["status"])
            self.assertEqual([self.id],sync.call_args.args[1]["purchase_request_ids"])
            response.close()

    def test_failed_emit_preserves_draft_and_does_not_send_docx(self):
        form=dict(self.form,acao="imprimir")
        with patch.object(mod,"registrar_historico",return_value={"id":77}) as register,patch.object(mod,"_sync_emitted_legacy_oc_to_erp",side_effect=ValueError("Quantidade insuficiente")),patch.object(mod,"gerar_word",return_value="fake.docx"):
            response=self.client.post("/gerar_oc",data=form)
        self.assertEqual(302,response.status_code)
        self.assertEqual(1,register.call_count)
        self.assertEqual("rascunho",register.call_args.kwargs["status"])
        self.assertIn("gestao-oc",response.headers["Location"])

    def test_request_link_cannot_be_removed_when_editing_existing_order(self):
        existing={"id":77,"tipo":"oc","status":"emitido","dados":{"purchase_request_ids":[self.id]}}
        form=dict(self.form,purchase_request_ids="[]",oc_historico_id="77")
        with patch.object(mod,"obter_historico_documento",return_value=existing),patch.object(mod,"registrar_historico",return_value={"id":77}),patch.object(mod,"_sync_emitted_legacy_oc_to_erp",return_value={"id":str(uuid4())}) as sync,patch.object(mod,"vincular_documento_erp"):
            response=self.client.post("/gerar_oc",data=form)
        self.assertEqual(302,response.status_code)
        self.assertEqual([self.id],sync.call_args.args[1]["purchase_request_ids"])

    def test_linked_emission_requires_buyer(self):
        self.role("PCP")
        with patch.object(mod,"registrar_historico") as register:
            response=self.client.post("/gerar_oc",data=self.form)
        self.assertEqual(403,response.status_code)
        register.assert_not_called()

    def test_ids_in_canonical_payload(self):
        with patch.object(mod,"_erp_stock_request",return_value={"id":str(uuid4())}) as proxy:
            mod._sync_emitted_legacy_oc_to_erp({"id":77},{"purchase_request_ids":[self.id]},[{"codigo":"MAT-001","qtd":2,"valor":10}],"51","Fornecedor")
        self.assertEqual([self.id],proxy.call_args.args[2]["purchase_request_ids"])

if __name__=="__main__":unittest.main()

