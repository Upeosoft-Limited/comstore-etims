"""Items registered on the device before the sale that sells them is signed.

Robeez, 2026-12-04: an item added after the item upload failed its first VAT sale
with "NO FIND PLU DATA (Code 337)".
"""

import json
from contextlib import contextmanager
from unittest.mock import patch

import frappe

from comstore_etims.fiscal import codes
from comstore_etims.fiscal.outcome import Outcome
from comstore_etims.fiscal.signer import InvoiceSigner
from comstore_etims.tasks import retry_failed_signing
from comstore_etims.tests import fixtures as fx
from comstore_etims.tests.test_signing import SigningCase

UPLOAD_PATH = "/api/upload-plu-data"
ACCEPTED = Outcome(status=200, body={"success": True, "message": "PLU data uploaded"})


def _new_item() -> str:
	return fx.item(f"CMS-NEW-{frappe.generate_hash(length=6)}", tax_type="A-Exempt")


def _requests(operation: str, since: str) -> list:
	return frappe.get_all(
		"Comstore Request",
		filters={"operation": operation, "creation": [">=", since]},
		fields=["name", "status", "request_body", "creation"],
		order_by="creation asc, name asc",
	)


@contextmanager
def _direct_device():
	"""The fixture device sends straight from this server for the length of a test."""
	device = fx.device()
	frappe.db.set_value(
		"Comstore Device", device.name, {"transport": "Direct", "api_url": "http://device.test"}
	)
	try:
		with patch("comstore_etims.fiscal.transport.frappe.enqueue"):  # the signature's own job
			yield
	finally:
		frappe.db.set_value("Comstore Device", device.name, {"transport": "Relay", "api_url": ""})


class TestRegisteringBeforeSigning(SigningCase):
	def setUp(self):
		self.since = frappe.utils.now()

	def test_a_relay_gets_the_new_item_ahead_of_the_signature(self):
		item = _new_item()
		inv = fx.invoice([(item, 1, 50)])
		sign = InvoiceSigner(inv.name).sign()
		uploads = _requests(codes.UPLOAD_ITEMS, self.since)
		self.assertEqual(len(uploads), 1)
		plus = json.loads(uploads[0].request_body)["plu_items"]
		self.assertEqual([p["plu_name"] for p in plus], [item])
		# The agent sends oldest first, so the item reaches the device before the sale.
		self.assertLess(
			(uploads[0].creation, uploads[0].name),
			(frappe.db.get_value("Comstore Request", sign.name, "creation"), sign.name),
		)
		self.assertEqual(sign.status, codes.QUEUED)

	def test_an_item_already_on_the_device_is_not_sent_again(self):
		item = _new_item()
		frappe.db.set_value("Item", item, {"comstore_uploaded": 1, "comstore_plu_no": 900001})
		inv = fx.invoice([(item, 1, 50)])
		self.assertIsNotNone(InvoiceSigner(inv.name).sign())
		self.assertEqual(_requests(codes.UPLOAD_ITEMS, self.since), [])

	def test_direct_registers_first_then_queues_the_signature(self):
		item = _new_item()
		inv = fx.invoice([(item, 1, 50)])
		fake = fx.FakeClient(ACCEPTED)
		with _direct_device():
			sign = InvoiceSigner(inv.name, client=fake).sign()
		self.assertEqual(fake.calls[0][:2], ("POST", UPLOAD_PATH))
		self.assertEqual(frappe.db.get_value("Item", item, "comstore_uploaded"), 1)
		self.assertIsNotNone(sign)
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "comstore_status"), "Queued")

	def test_a_refused_item_fails_the_invoice_in_words_and_is_not_signed(self):
		item = _new_item()
		inv = fx.invoice([(item, 1, 50)])
		refusal = Outcome(
			status=500, body={"success": False, "message": "PLU name already exists (Code 353)"}
		)
		with _direct_device():
			sign = InvoiceSigner(inv.name, client=fx.FakeClient(refusal)).sign()
		self.assertIsNone(sign)
		row = frappe.db.get_value(
			"Sales Invoice", inv.name, ["comstore_status", "comstore_error"], as_dict=True
		)
		self.assertEqual(row.comstore_status, "Failed")
		self.assertIn(item, row.comstore_error)
		self.assertIn("Code 353", row.comstore_error)
		self.assertEqual(_requests(codes.SIGN_INVOICE, self.since), [])

	def test_an_unreachable_device_still_queues_the_signature(self):
		"""Out of reach is retried; it must not strand the invoice as Failed."""
		item = _new_item()
		inv = fx.invoice([(item, 1, 50)])
		with _direct_device():
			sign = InvoiceSigner(
				inv.name, client=fx.FakeClient(Outcome(status=0, error="Could not reach"))
			).sign()
		self.assertIsNotNone(sign)
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "comstore_status"), "Queued")

	def test_the_retry_registers_missing_items_before_sending_again(self):
		item = _new_item()
		frappe.db.set_value("Item", item, {"comstore_uploaded": 1, "comstore_plu_no": 900002})
		inv = fx.invoice([(item, 1, 50)])
		sign = InvoiceSigner(inv.name).sign()
		frappe.db.set_value(
			"Comstore Request",
			sign.name,
			{"status": codes.FAILED, "http_status": 0, "error": "Could not reach", "attempts": 1},
		)
		frappe.db.set_value("Item", item, "comstore_uploaded", 0)  # e.g. lost from the device
		since = frappe.utils.now()
		retry_failed_signing()
		self.assertEqual(len(_requests(codes.UPLOAD_ITEMS, since)), 1)
		self.assertEqual(frappe.db.get_value("Comstore Request", sign.name, "status"), codes.QUEUED)
