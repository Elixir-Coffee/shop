"""The store assistant's endpoints for the Shop page.

The conversation, the model and the confirmations live in agent_commerce; these endpoints
keep the names the page calls, check the caller manages the store, and delegate.

The AI assistant settings endpoints (``get_ai_settings``, ``save_ai_settings``, ``ai_spend``)
check the caller like the rest: ``only_managers`` asks for the roles agent_commerce's
``can_manage_settings`` does (Shop Manager or System Manager), so Shop and Desk still agree about
who may change the key, and a site without agent_commerce refuses a stranger as one, not as a
missing app (PR-Foundry/framework#463).
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from shop.api import only_managers

NOT_INSTALLED = "The assistant isn't installed on this site."


def delegate(function: str, **kwargs):
	"""Call ``agent_commerce.api.<function>``, or say the assistant is missing."""
	if "agent_commerce" not in frappe.get_installed_apps():
		frappe.throw(_(NOT_INSTALLED))
	return frappe.get_attr(f"agent_commerce.api.{function}")(**kwargs)


@frappe.whitelist(methods=["POST"])
def send(message: str, session: str | None = None) -> dict:
	"""Ask the store assistant to do something. Changes it proposes wait for approval."""
	only_managers()
	return delegate("send", message=message, conversation=session)


@frappe.whitelist(methods=["POST"])
def approve(action: str) -> dict:
	"""Approve one change the assistant proposed."""
	only_managers()
	return delegate("approve", action=action)


@frappe.whitelist(methods=["POST"])
def reject(action: str) -> dict:
	"""Reject one change the assistant proposed."""
	only_managers()
	return delegate("reject", action=action)


@frappe.whitelist(methods=["POST"])
def approve_all(batch: str) -> dict:
	"""Approve every change still waiting in one batch."""
	only_managers()
	return delegate("approve_all", batch=batch)


@frappe.whitelist()
def get_session(session: str) -> dict:
	"""One of the caller's assistant conversations, with its messages and actions."""
	only_managers()
	return delegate("get_conversation", conversation=session)


@frappe.whitelist()
def list_sessions() -> list[dict]:
	"""The caller's assistant conversations, newest first."""
	only_managers()
	return delegate("list_conversations")


# The settings endpoints take agent_commerce's own budgets: readers 120 a minute, the save 30.
@frappe.whitelist()
@rate_limit(limit=120, seconds=60, user_based=True)
def get_ai_settings() -> dict:
	"""The shop's AI account, budget and brand voice; the API keys only as ``*_set`` flags."""
	only_managers()
	return delegate("get_settings")


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=30, seconds=60, user_based=True)
def save_ai_settings(
	values: str | dict, api_key: str | None = None, fallback_api_key: str | None = None
) -> dict:
	"""Save the AI assistant settings. A key left out (None) is kept, "" removes it."""
	only_managers()
	return delegate("save_settings", values=values, api_key=api_key, fallback_api_key=fallback_api_key)


@frappe.whitelist()
@rate_limit(limit=120, seconds=60, user_based=True)
def ai_spend() -> dict:
	"""What the store assistant has cost: the last 24 hours against the cap, and this month."""
	only_managers()
	return delegate("spend")
