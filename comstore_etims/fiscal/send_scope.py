"""Which submitted invoices go to KRA on their own."""

from frappe import _
from frappe.utils import flt

from comstore_etims.fiscal.config import ComstoreConfig


class SendScope:
	"""Decides whether an invoice is sent for signing when it is submitted.

	Everything is sent unless the shop asked for only invoices that carry VAT.
	A sale the seller marked as carrying no VAT is then left alone: it would only
	be refused as a tax mismatch on an item registered at 16%. Its credit note has
	no VAT either, so it is left alone too and never points at an unsigned sale.
	"""

	def __init__(self, config: ComstoreConfig):
		self.config = config

	def reason_not_sent(self, invoice) -> str | None:
		"""Why this invoice stays off the device, or None to send it."""
		if not self.config.send_taxed_only or self._carries_vat(invoice):
			return None
		return _("Not sent to KRA: the invoice carries no VAT.")

	@staticmethod
	def _carries_vat(invoice) -> bool:
		return any(flt(row.get("base_tax_amount")) for row in invoice.get("taxes") or [])
