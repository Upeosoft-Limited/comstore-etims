"""Items registered on the device before the sale that sells them is signed.

The device refuses a sale line it has no PLU for ("NO FIND PLU DATA", Code 337).
Items were only registered by the Upload items button, so an item added later
failed the first VAT sale it was on (Robeez, RBZ-INV-0170, 2026-12-04).
"""

import frappe
from frappe import _

from comstore_etims.fiscal import codes
from comstore_etims.fiscal.operations import UploadItems
from comstore_etims.fiscal.outcome import Outcome


class ItemRegistration:
	"""Registers an invoice's missing items on its device. Says in words why it could not."""

	def __init__(self, device, config, client=None):
		self.device = device
		self.config = config
		self.client = client

	def register_for(self, invoice) -> str | None:
		"""None once every item on the invoice is on the device (or queued ahead, on a relay)."""
		missing = self.missing(invoice)
		if not missing:
			return None
		from comstore_etims.fiscal.request_queue import RequestQueue

		request = RequestQueue.submit(
			UploadItems(self.device, missing, self.config), now=True, client=self.client
		)
		request.reload()
		# A relay sends it later, but before the signature queued after it.
		if request.status in (codes.DONE, codes.QUEUED):
			return None
		# Out of reach: the signature is queued all the same and fails the same way;
		# its retry (tasks.retry_failed_signing) registers the items again first.
		if Outcome(status=request.http_status or 0, error=request.error or "").transient:
			return None
		return _("Could not register {0} on the eTIMS device, so the sale was not sent: {1}").format(
			", ".join(missing), request.error or _("no answer")
		)

	@staticmethod
	def missing(invoice) -> list[str]:
		item_codes = list(dict.fromkeys(row.item_code for row in invoice.items if row.item_code))
		if not item_codes:
			return []
		return frappe.get_all(
			"Item",
			filters={"name": ["in", item_codes], "comstore_uploaded": 0},
			pluck="name",
			order_by="name",
		)
