from collections import defaultdict

import frappe
import requests

from frappe import _
from frappe.utils import flt, getdate, nowdate


def execute_external_erp(model, method, domain=None, options=None):
    """Execute External ERP JSON-RPC API using site configuration."""

    url = frappe.conf.get("external_erp_url")
    database = frappe.conf.get("external_erp_database")
    uid = frappe.conf.get("external_erp_uid")
    api_key = frappe.conf.get("external_erp_api_key")

    if not all([url, database, uid, api_key]):
        frappe.throw(_("External ERP configuration is incomplete."))

    payload = {
        "jsonrpc": "2.0",
        "method": "call",
        "id": 1,
        "params": {
            "service": "object",
            "method": "execute_kw",
            "args": [
                database,
                int(uid),
                api_key,
                model,
                method,
                [domain if domain is not None else []],
                options or {},
            ],
        },
    }

    try:
        response = requests.post(
            url,
            json=payload,
            timeout=60,
        )
        response.raise_for_status()
        result = response.json()

    except (requests.RequestException, ValueError):
        frappe.log_error(
            title="External ERP Connection Error",
            message=frappe.get_traceback(),
        )
        frappe.throw(_("Unable to connect to External ERP."))

    if result.get("error"):
        frappe.log_error(
            title="External ERP API Error",
            message=str(result["error"]),
        )
        frappe.throw(_("External ERP API request failed."))

    return result.get("result", [])


def get_or_create_supplier(partner):
    """Return an existing Supplier or create one."""

    if not partner:
        frappe.throw(_("Supplier is missing."))

    supplier_name = partner[1]

    supplier = frappe.db.get_value(
        "Supplier",
        {"supplier_name": supplier_name},
        "name",
    )

    if supplier:
        return supplier

    supplier = frappe.get_doc({
        "doctype": "Supplier",
        "supplier_name": supplier_name,
        "supplier_group": "Distributors",
        "supplier_type": "Company",
    })

    supplier.insert()

    return supplier.name


def get_or_create_item(item_code, product_name, uom):
    """Return an existing Item or create one with the external UOM."""

    if not item_code:
        frappe.throw(_("Item Code is missing."))

    if frappe.db.exists("Item", item_code):
        return item_code

    item = frappe.get_doc({
        "doctype": "Item",
        "item_code": item_code,
        "item_name": product_name,
        "item_group": "Products",
        "stock_uom": uom,
        "is_stock_item": 1,
        "is_purchase_item": 1,
    })

    item.insert()

    return item.name


@frappe.whitelist(methods=["POST"])
def import_external_purchase_orders():
    """Import the latest Purchase Orders from External ERP."""

    result = {
        "created": [],
        "skipped": [],
        "failed": [],
    }

    # --------------------------------------------------
    # Fetch Purchase Orders
    # --------------------------------------------------

    external_orders = execute_external_erp(
        "purchase.order",
        "search_read",
        domain=[
            ["state", "in", ["purchase", "done"]],
            ["name", "not ilike", "RMA%"],
        ],
        options={
            "fields": [
                "id",
                "name",
                "partner_id",
                "date_order",
                "currency_id",
                "currency_rate",
                "picking_type_id",
            ],
            "order": "create_date desc, id desc",
            "limit": 20,
        },
    )

    if not external_orders:
        return {
            **result,
            "created_count": 0,
            "skipped_count": 0,
            "failed_count": 0,
        }

    external_ids = [str(order["id"]) for order in external_orders]

    existing_ids = set(
        frappe.get_all(
            "Purchase Order",
            filters={
                "external_po_id": ["in", external_ids]
            },
            pluck="external_po_id",
        )
    )

    new_orders = []

    for order in external_orders:
        if str(order["id"]) in existing_ids:
            result["skipped"].append({
                "external_po": order["name"],
                "reason": "Already imported",
            })

            break

        new_orders.append(order)

    if not new_orders:
        return {
            **result,
            "created_count": 0,
            "skipped_count": len(result["skipped"]),
            "failed_count": 0,
        }

    # --------------------------------------------------
    # Fetch Warehouse Mappings
    # --------------------------------------------------

    picking_type_ids = list({
        order["picking_type_id"][0]
        for order in new_orders
        if order.get("picking_type_id")
    })

    picking_types = execute_external_erp(
        "stock.picking.type",
        "search_read",
        domain=[["id", "in", picking_type_ids]],
        options={
            "fields": ["id", "warehouse_id"],
        },
    ) if picking_type_ids else []

    external_warehouse_ids = list({
        picking_type["warehouse_id"][0]
        for picking_type in picking_types
        if picking_type.get("warehouse_id")
    })

    external_warehouses = execute_external_erp(
        "stock.warehouse",
        "search_read",
        domain=[["id", "in", external_warehouse_ids]],
        options={
            "fields": ["id", "name", "code"],
        },
    ) if external_warehouse_ids else []

    warehouse_code_map = {
        wh["id"]: wh["code"]
        for wh in external_warehouses
    }

    warehouse_map = {}

    for picking_type in picking_types:
        external_warehouse = picking_type.get("warehouse_id")

        if not external_warehouse:
            continue

        warehouse_code = warehouse_code_map.get(
            external_warehouse[0]
        )

        if not warehouse_code:
            continue

        warehouse = frappe.db.get_value(
            "Warehouse",
            {"external_wh_id": warehouse_code},
            "name",
        )

        if warehouse:
            warehouse_map[picking_type["id"]] = warehouse

    # --------------------------------------------------
    # Fetch Purchase Order Lines
    # --------------------------------------------------

    order_ids = [order["id"] for order in new_orders]

    lines = execute_external_erp(
        "purchase.order.line",
        "search_read",
        [["order_id", "in", order_ids]],
        {
            "fields": [
                "id",
                "order_id",
                "product_code",
                "product_name",
                "product_qty",
                "product_uom",
                "price_unit",
                "date_planned",
                "display_type",
            ],
            "order": "order_id asc, id asc",
            "limit": 0,
        },
    )

    lines_by_order = defaultdict(list)

    for line in lines:
        if line.get("display_type"):
            continue

        if line.get("order_id"):
            lines_by_order[line["order_id"][0]].append(line)

    # --------------------------------------------------
    # Create Purchase Orders
    # --------------------------------------------------

    for order in new_orders:
        try:
            company = frappe.defaults.get_user_default("Company")

            # Get warehouse for this Purchase Order
            picking_type = order.get("picking_type_id")

            if not picking_type:
                frappe.throw(
                    _("Deliver To is missing in External Purchase Order.")
                )

            warehouse = warehouse_map.get(picking_type[0])

            if not warehouse:
                frappe.throw(
                    _("ERPNext Warehouse mapping not found for {0}.").format(
                        picking_type[1]
                    )
                )

            supplier = get_or_create_supplier(order.get("partner_id"))

            # Currency from External ERP
            currency_data = order.get("currency_id")
            currency_rate = order.get("currency_rate")

            if not currency_data:
                frappe.throw(_("Currency is missing."))

            currency = currency_data[1]

            if not frappe.db.exists("Currency", currency):
                frappe.throw(
                    _("Currency {0} does not exist in ERPNext.").format(
                        currency
                    )
                )

            order_lines = lines_by_order.get(order["id"], [])

            po = frappe.new_doc("Purchase Order")

            po.supplier = supplier
            po.company = company
            po.currency = currency

            po.external_po_id = str(order["id"])
            po.external_po_reference = order.get("name")

            po.transaction_date = getdate(order["date_order"])
            po.conversion_rate = currency_rate
            po.set_warehouse = warehouse

            # --------------------------------------------------
            # Items
            # --------------------------------------------------

            for line in order_lines:
                item_code = line.get("product_code")
                product_name = line.get("product_name")

                if not item_code:
                    frappe.throw(
                        _("SKU missing for product {0}.").format(
                            product_name
                        )
                    )

                # Get UOM from External ERP
                uom_data = line.get("product_uom")

                if not uom_data:
                    frappe.throw(
                        _("UOM missing for Item {0}.").format(
                            item_code
                        )
                    )

                external_uom = uom_data[1].strip()

                if not frappe.db.exists("UOM", external_uom):
                    frappe.throw(
                        _("UOM {0} does not exist in ERPNext.").format(
                            external_uom
                        )
                    )

                # Create Item if missing
                item_code = get_or_create_item(
                    item_code,
                    product_name,
                    external_uom
                )

                item_uom = frappe.db.get_value(
                    "Item", item_code, "stock_uom"
                )

                qty = flt(line.get("product_qty"))

                if qty <= 0:
                    frappe.throw(
                        _("Invalid quantity for Item {0}.").format(
                            item_code
                        )
                    )

                if item_uom != external_uom:
                    frappe.throw(
                        _(
                            "UOM mismatch for Item {0}: "
                            "External ERP uses {1}, "
                            "but ERPNext Item uses {2}."
                        ).format(
                            item_code,
                            external_uom,
                            item_uom,
                        )
                    )

                po.append(
                    "items",
                    {
                        "item_code": item_code,
                        "qty": qty,
                        "uom": item_uom,
                        "conversion_factor": 1,
                        "rate": flt(line.get("price_unit")),
                        "warehouse": warehouse,
                        "schedule_date": (
                            getdate(line["date_planned"])
                            if line.get("date_planned")
                            else getdate(nowdate())
                        ),
                    },
                )

            po.insert()

            result["created"].append({
                "external_po": order["name"],
                "erpnext_po": po.name,
            })

        except Exception as e:
            result["failed"].append({
                "external_po": order["name"],
                "reason": str(e),
            })

    return {
        **result,
        "created_count": len(result["created"]),
        "skipped_count": len(result["skipped"]),
        "failed_count": len(result["failed"]),
    }