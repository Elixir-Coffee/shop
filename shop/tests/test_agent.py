import importlib.util
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from shop.agent import chat
from shop.agent import setup as agent_setup
from shop.tests.demo_data import uses_demo_data

SHOP_ROOT = Path(__file__).resolve().parents[1]
MUST_WRITE = {
	"add_product",
	"update_product",
	"add_product_with_options",
	"update_variant",
	"set_stock",
	"mark_order_paid",
	"fulfill_order",
	"cancel_order",
	"delete_review",
	"approve_review",
	"reject_review",
	"create_discount",
	"set_discount_enabled",
	"update_store_settings",
	"load_sample_catalog",
	"send_to_fulfillment",
	"record_shipment",
}


def shop_tools():
	"""The tool module, imported lazily: it needs agent_commerce, which not every site has."""
	if "agent_commerce" not in frappe.get_installed_apps():
		raise unittest.SkipTest("agent_commerce is not installed")
	from shop.agent import tools

	return tools


def tool_source() -> str:
	return (SHOP_ROOT / "agent" / "tools.py").read_text()


def decorator_calls() -> dict[str, str]:
	"""Each tool's decorator line, by function name, read from the source."""
	found = {}
	lines = tool_source().splitlines()
	for index, line in enumerate(lines):
		if line.startswith("@agent_tool("):
			# The formatter may wrap a long decorator over several lines: read up to the def.
			end = next(i for i in range(index, len(lines)) if lines[i].startswith("def "))
			found[re.match(r"def (\w+)", lines[end]).group(1)] = " ".join(lines[index:end])
	return found


def tool_names() -> list[str]:
	return re.findall(r"^def ([a-z]\w*)", tool_source(), re.M)


# The shop-facing prose each write tool lets agent_commerce check for banned terms. Pinned exactly:
# a later change has to update this map on purpose. Identifiers (codes, slugs, order and coupon
# names, tracking numbers), prices, quantities and flags are never text.
TEXT_PARAMS = {
	"add_product": ("product_name", "short_description", "description"),
	"update_product": ("product_name", "short_description", "description", "highlights"),
	"add_product_with_options": ("product_name", "options"),
	"update_variant": (),
	"set_stock": (),
	"mark_order_paid": (),
	"fulfill_order": (),
	"cancel_order": (),
	"delete_review": (),
	"approve_review": (),
	"reject_review": (),
	"create_discount": (),
	"set_discount_enabled": (),
	"update_store_settings": ("store_name",),
	"load_sample_catalog": (),
	"send_to_fulfillment": (),
	"record_shipment": ("carrier",),
}


@uses_demo_data
class TestAgentTools(IntegrationTestCase):
	def test_no_flow_import_anywhere(self):
		hits = [
			f"{path}: {line.strip()}"
			for path in SHOP_ROOT.rglob("*.py")
			if path != Path(__file__)
			for line in path.read_text().splitlines()
			if re.match(r"\s*(from flow\b|import flow\b)", line)
		]
		self.assertEqual(hits, [])

	def test_tools_register_with_agent_commerce(self):
		if "agent_commerce" not in frappe.get_installed_apps():
			self.skipTest("agent_commerce is not installed")
		from agent_commerce import registry

		registry.load_tools()
		ours = {
			name: spec for name, spec in registry.REGISTRY.items() if spec.fn.__module__ == "shop.agent.tools"
		}
		self.assertEqual(len(ours), 34)
		self.assertEqual(set(ours), set(tool_names()))

	def test_every_write_tool_is_staff_only_and_titled(self):
		decorators = decorator_calls()
		self.assertEqual(set(decorators), set(tool_names()))
		writes = {name for name, call in decorators.items() if "writes=True" in call}
		self.assertEqual(writes, MUST_WRITE)
		for name, call in decorators.items():
			self.assertIn('audiences={"staff"}', call, f"{name} must be for staff only")
			if name in writes:
				self.assertRegex(call, r'title="[^"]{3,}"', f"{name} needs a plain title")

	def test_every_write_tool_declares_text_params(self):
		shop_tools()
		from agent_commerce import registry

		registry.load_tools()
		ours = {
			name: spec for name, spec in registry.REGISTRY.items() if spec.fn.__module__ == "shop.agent.tools"
		}
		self.assertEqual(set(TEXT_PARAMS), MUST_WRITE)
		declared = {name: tuple(spec.text_params) for name, spec in ours.items() if spec.writes}
		self.assertEqual(declared, TEXT_PARAMS)
		for name, spec in ours.items():
			if not spec.writes:
				self.assertEqual(
					tuple(spec.text_params), (), f"read-only {name} must not declare text_params"
				)

	def test_banned_term_refuses_text_change_but_not_a_price_only_change(self):
		"""Through a real Shop write tool: new prose with a banned term is refused at propose,
		a price change on a product already named with the term is not."""
		shop_tools()
		from agent_commerce import approvals

		term = "zorkmidtestterm"
		settings = frappe.get_doc("Agent Commerce Settings")
		saved = settings.banned_terms
		batch = "test-banned-text-params"
		frappe.set_user("Administrator")
		try:
			settings.banned_terms = term
			settings.save(ignore_permissions=True)
			with self.assertRaises(frappe.ValidationError) as refused:
				approvals.propose(
					"update_product",
					{"product": "shop-test-mug", "description": f"A lovely {term.upper()} mug"},
					conversation=None,
					batch=batch,
				)
			# the reason the model is given, so it rewrites the text rather than retrying it
			self.assertIn("This change uses a term the shop doesn't allow.", str(refused.exception))
			ok = approvals.propose(
				"update_product",
				{"product": f"shop-test-{term}-mug", "price": 12.5},
				conversation=None,
				batch=batch,
			)
			self.assertEqual(ok["status"], "proposed")
		finally:
			# No rollback: the class's demo data is uncommitted and a rollback would wipe it.
			settings = frappe.get_doc("Agent Commerce Settings")
			settings.banned_terms = saved
			settings.save(ignore_permissions=True)
			for name in frappe.get_all("Agent Action", filters={"batch": batch}, pluck="name"):
				frappe.delete_doc("Agent Action", name, force=True, ignore_permissions=True)

	def test_tools_call_shop_api_only(self):
		source = (SHOP_ROOT / "agent" / "tools.py").read_text()
		# Tools reach data through shop.api only; the one frappe call allowed is frappe.enqueue,
		# which load_sample_catalog uses to queue the demo setup job (it writes nothing itself).
		forbidden = (
			".save(",
			".insert(",
			"frappe.get_doc(",
			"frappe.new_doc(",
			"frappe.delete_doc(",
			"frappe.db.set_value",
			"frappe.db.delete",
			"frappe.db.sql",
		)
		for pattern in forbidden:
			self.assertNotIn(pattern, source)

	def test_sample_catalogue_job_waits_for_the_commit(self):
		"""A rolled-back approval must not have started the demo job (final review M4)."""
		tools = shop_tools()
		with patch.object(tools.frappe, "enqueue") as enqueue:
			tools.load_sample_catalog()
		enqueue.assert_called_once()
		self.assertIs(enqueue.call_args.kwargs.get("enqueue_after_commit"), True)

	def test_sample_catalogue_leaves_out_the_public_coupon(self):
		"""Mutation: drop with_coupon=False (a manager's approval on a live store publishes a
		storewide WELCOME10 10% code)."""
		tools = shop_tools()
		with patch.object(tools.frappe, "enqueue") as enqueue:
			tools.load_sample_catalog()
		self.assertIs(enqueue.call_args.kwargs.get("with_coupon"), False)

	def test_module_imports_without_agent_commerce(self):
		# Hide agent_commerce from the import system and execute this file afresh: the module
		# must not need the app at import time, or the absent-app tests could never run.
		hidden = {"agent_commerce": None, "agent_commerce.registry": None, "shop.agent.tools": None}
		spec = importlib.util.spec_from_file_location("shop_test_agent_probe", __file__)
		module = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, hidden):
			spec.loader.exec_module(module)
			# import_module, not "from shop.agent import tools": that finds the attribute a
			# test run earlier left on the package and never consults sys.modules.
			with self.assertRaises(ImportError):
				importlib.import_module("shop.agent.tools")
		self.assertTrue(hasattr(module, "TestAgentTools"))

	def test_status_when_agent_commerce_absent(self):
		without = [app for app in frappe.get_installed_apps() if app != "agent_commerce"]
		with patch("frappe.get_installed_apps", return_value=without):
			status = agent_setup.get_agent_status()
		self.assertEqual(
			{k: status[k] for k in ("installed", "ready", "reason")},
			{"installed": False, "ready": False, "reason": "not_installed"},
		)

	def test_chat_endpoints_say_so_when_agent_commerce_absent(self):
		without = [app for app in frappe.get_installed_apps() if app != "agent_commerce"]
		calls = {
			"send": ("hello",),
			"approve": ("A",),
			"reject": ("A",),
			"approve_all": ("B",),
			"get_session": ("C",),
			"list_sessions": (),
		}
		with patch("frappe.get_installed_apps", return_value=without):
			for name, args in calls.items():
				with self.assertRaises(frappe.ValidationError, msg=name) as caught:
					getattr(chat, name)(*args)
				self.assertIn("isn't installed", str(caught.exception))

	def test_chat_endpoints_check_manager_first(self):
		calls = {
			"send": ("hello",),
			"approve": ("A",),
			"reject": ("A",),
			"approve_all": ("B",),
			"get_session": ("C",),
			"list_sessions": (),
		}
		with (
			patch("shop.agent.chat.only_managers", side_effect=frappe.PermissionError),
			patch("shop.agent.chat.delegate") as delegate,
		):
			for name, args in calls.items():
				with self.assertRaises(frappe.PermissionError, msg=name):
					getattr(chat, name)(*args)
		delegate.assert_not_called()

	def test_chat_endpoints_delegate_with_the_pages_names(self):
		expected = {
			"send": ("send", {"message": "hi", "conversation": "S"}),
			"approve": ("approve", {"action": "A"}),
			"reject": ("reject", {"action": "A"}),
			"approve_all": ("approve_all", {"batch": "B"}),
			"get_session": ("get_conversation", {"conversation": "S"}),
			"list_sessions": ("list_conversations", {}),
		}
		args = {
			"send": ("hi", "S"),
			"approve": ("A",),
			"reject": ("A",),
			"approve_all": ("B",),
			"get_session": ("S",),
			"list_sessions": (),
		}
		for name, (target, kwargs) in expected.items():
			with patch("shop.agent.chat.only_managers"), patch("shop.agent.chat.delegate") as delegate:
				getattr(chat, name)(*args[name])
			delegate.assert_called_once_with(target, **kwargs)
		self.assertFalse(hasattr(chat, "answer"))
		self.assertFalse(hasattr(chat, "stop"))

	def test_ai_settings_endpoints_delegate_to_agent_commerce(self):
		expected = {
			"get_ai_settings": ((), "get_settings", {}),
			"save_ai_settings": (
				({"model": "m"}, "sk-new", ""),
				"save_settings",
				{"values": {"model": "m"}, "api_key": "sk-new", "fallback_api_key": ""},
			),
			"ai_spend": ((), "spend", {}),
		}
		for name, (args, target, kwargs) in expected.items():
			with patch("shop.agent.chat.delegate", return_value={"ok": name}) as delegate:
				self.assertEqual(getattr(chat, name)(*args), {"ok": name})
			delegate.assert_called_once_with(target, **kwargs)
		# keys left out stay None, so agent_commerce keeps the stored ones
		with patch("shop.agent.chat.delegate") as delegate:
			chat.save_ai_settings({"model": "m"})
		delegate.assert_called_once_with(
			"save_settings", values={"model": "m"}, api_key=None, fallback_api_key=None
		)

	def test_ai_settings_endpoints_say_so_when_agent_commerce_absent(self):
		without = [app for app in frappe.get_installed_apps() if app != "agent_commerce"]
		calls = {"get_ai_settings": (), "save_ai_settings": ({"model": "m"},), "ai_spend": ()}
		with patch("frappe.get_installed_apps", return_value=without):
			for name, args in calls.items():
				with self.assertRaises(frappe.ValidationError, msg=name) as caught:
					getattr(chat, name)(*args)
				self.assertIn("isn't installed", str(caught.exception))

	def test_ai_settings_endpoints_check_manager_first(self):
		calls = {"get_ai_settings": (), "save_ai_settings": ({"model": "m"},), "ai_spend": ()}
		with (
			patch("shop.agent.chat.only_managers", side_effect=frappe.PermissionError),
			patch("shop.agent.chat.delegate") as delegate,
		):
			for name, args in calls.items():
				with self.assertRaises(frappe.PermissionError, msg=name):
					getattr(chat, name)(*args)
		delegate.assert_not_called()

	def test_ai_settings_endpoints_refuse_a_non_manager_without_agent_commerce(self):
		"""PR-Foundry/framework#463: a site without agent_commerce still refuses a non-manager."""
		user = "agent-ai-settings-noapp@example.test"
		frappe.set_user("Administrator")
		_purge_user(user)
		frappe.get_doc(
			{
				"doctype": "User",
				"email": user,
				"first_name": "AI Settings No App",
				"send_welcome_email": 0,
				"roles": [{"role": "Sales User"}],
			}
		).insert(ignore_permissions=True)
		without = [app for app in frappe.get_installed_apps() if app != "agent_commerce"]
		calls = {"get_ai_settings": (), "save_ai_settings": ({"model": "m"},), "ai_spend": ()}
		try:
			frappe.set_user(user)
			with patch("frappe.get_installed_apps", return_value=without):
				for name, args in calls.items():
					with self.assertRaises(frappe.PermissionError, msg=name):
						getattr(chat, name)(*args)
		finally:
			frappe.set_user("Administrator")
			_purge_user(user)

	def test_ai_settings_endpoints_refuse_a_non_manager_through_agent_commerce(self):
		"""Behind Shop's own check, agent_commerce's settings gate refuses too."""
		shop_tools()
		user = "agent-ai-settings-staff@example.test"
		frappe.set_user("Administrator")
		# A row left by an earlier run that committed would make the insert collide.
		_purge_user(user)
		frappe.get_doc(
			{
				"doctype": "User",
				"email": user,
				"first_name": "AI Settings Staff",
				"send_welcome_email": 0,
				"roles": [{"role": "Sales User"}],
			}
		).insert(ignore_permissions=True)
		before = frappe.get_doc("Agent Commerce Settings").model
		calls = {
			"get_ai_settings": (),
			"save_ai_settings": ({"model": "not-allowed-model"}, "sk-not-allowed"),
			"ai_spend": (),
		}
		try:
			frappe.set_user(user)
			for name, args in calls.items():
				with self.assertRaises(frappe.PermissionError, msg=name):
					getattr(chat, name)(*args)
		finally:
			# No rollback: the class's demo data is uncommitted and a rollback would wipe it.
			frappe.set_user("Administrator")
			_purge_user(user)
		self.assertEqual(frappe.get_doc("Agent Commerce Settings").model, before)

	def test_read_tools_return_live_data(self):
		tools = shop_tools()
		overview = tools.store_overview()
		self.assertIn("performance", overview)
		self.assertIn("today", overview)
		listing = tools.list_products(search="mug")
		self.assertTrue(listing["products"])
		detail = tools.product_details(product=listing["products"][0]["name"])
		self.assertTrue(detail["product_name"])
		self.assertTrue(tools.stock_levels(low_only=True)["total"] >= 0)
		self.assertIsInstance(tools.list_discounts(), list)
		self.assertIn("enable_cod", tools.store_settings())
		self.assertTrue(tools.setup_progress())

	def test_tool_arguments_are_validated(self):
		tools = shop_tools()
		with self.assertRaises(Exception):
			tools.set_stock(item_code="SHOP-DEMO-003", qty="not a number")

	def test_update_product_preserves_untouched_fields(self):
		tools = shop_tools()
		before = tools.product_details(product="ceramic-mug")
		tools.update_product(product="ceramic-mug", short_description="Temporary copy for tests")
		after = tools.product_details(product="ceramic-mug")
		self.assertEqual(after["short_description"], "Temporary copy for tests")
		self.assertEqual(after["price"], before["price"])
		self.assertEqual(after["compare_at_price"], before["compare_at_price"])
		self.assertEqual(len(after["images"]), len(before["images"]))
		tools.update_product(product="ceramic-mug", short_description=before["short_description"])


def _purge_user(email):
	"""Delete a test user with the rows its insert made (Contact, Drive and Notification Settings).

	Without a rollback, unlike test_agent_status._delete_user: this class's demo data is uncommitted.
	"""
	for contact in frappe.get_all("Contact", filters={"email_id": email}, pluck="name"):
		frappe.delete_doc("Contact", contact, force=True, ignore_permissions=True)
	if frappe.db.exists("User", email):
		frappe.delete_doc("User", email, force=True, ignore_permissions=True)
	for doctype in ("Drive Settings", "Notification Settings"):
		if frappe.db.table_exists(doctype) and frappe.db.exists(doctype, email):
			frappe.delete_doc(doctype, email, force=True, ignore_permissions=True)
