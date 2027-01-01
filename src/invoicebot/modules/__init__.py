"""ERP areas; each is a package with one public `api.py` (R-K2)."""

from collections.abc import Mapping
from functools import partial

from invoicebot.kernel.wiring import ModuleFactory
from invoicebot.modules.admin import api as admin
from invoicebot.modules.bank import api as bank
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import module as expenses
from invoicebot.modules.exports import module as exports
from invoicebot.modules.inbox import door as inbox_door
from invoicebot.modules.inbox import module as inbox
from invoicebot.modules.partner import module as partner
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.purchases import module as purchases
from invoicebot.modules.receipts import api as receipts
from invoicebot.modules.results import module as results
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales import module as sales
from invoicebot.modules.tax import module as tax

#: Every module the bot can enable, by name; ``erp.yaml`` picks from these (R-K17).
AVAILABLE: Mapping[str, ModuleFactory] = {
    admin.NAME: admin.build,
    bank.NAME: bank.build,
    catalog.NAME: catalog.build,
    expenses.NAME: partial(
        expenses.build,
        containers=sales_api.containers,
        goods=purchases_api.figures.supplier_expenses,
        mail_door=inbox_door.DOOR,
    ),
    exports.NAME: exports.build,
    inbox.NAME: inbox.build,
    partner.NAME: partner.build,
    purchases.NAME: partial(purchases.build, sale_cancelled=sales_api.is_cancelled),
    receipts.NAME: receipts.build,
    results.NAME: results.build,
    sales.NAME: sales.build,
    tax.NAME: tax.build,
}
